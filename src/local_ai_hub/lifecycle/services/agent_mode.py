"""Simple-mode "交给 AI" (Agent mode) service (v0.27.0 MVP).

The service turns a plain-language request into a visible task timeline:

1. deterministic (rule based) planning from a local snapshot, optionally
   enhanced by the local text model without ever blocking the UI;
2. a single approval card for every change (model download, tool install,
   config edit, skill install, MCP registration, external engine launch) with a
   second confirmation for admin / third-party code items;
3. a controlled executor that reuses the existing deployment / coding tools /
   skill registry / external MCP services, backs up configs first and can roll
   changes back;
4. a lightweight engine hand-off (Claude Code / Codex / OpenCode / OpenClaw /
   DSH when installed, otherwise the built-in controlled executor).

All write actions are restricted to the task workspace, the application data
directory, or paths the user explicitly picked as the working directory.
Third-party skill content is treated as untrusted data: it is pinned to a
commit, hashed, statically audited and never executed during installation.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import queue
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.fsutil import atomic_write_json, atomic_write_text
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.deploy.runner import http_json
from local_ai_hub.lifecycle.services.agent_engines import (
    EngineRegistry,
    make_agent_prompt,
)
from local_ai_hub.lifecycle.services.workbench import OPENAI_COMPATIBLE_RUNTIMES, openai_chat
from local_ai_hub.trust_snapshot import (
    TrustSnapshotClient,
    blacklist_match,
    index_entry,
)
from local_ai_hub.winproc import hidden_subprocess_kwargs

AGENT_TASK_PREFIX = "ag-"
MAX_ARCHIVE_BYTES = 30 * 1024 * 1024
MAX_SKILL_FILES = 200
MAX_SKILL_FILE_BYTES = 2 * 1024 * 1024
MAX_SKILL_TOTAL_BYTES = 15 * 1024 * 1024
MAX_ENGINE_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_ENGINE_EVENTS = 400
MAX_TIMELINE_ITEMS = 400
LOCAL_AGENT_MAX_STEPS = 10
LOCAL_AGENT_MAX_READ_BYTES = 512 * 1024
LOCAL_AGENT_MAX_WRITE_BYTES = 512 * 1024
LOCAL_AGENT_MAX_SCRIPT_SECONDS = 60
WORKSPACE_SNAPSHOT_MAX_FILES = 400
WORKSPACE_SNAPSHOT_MAX_BYTES = 20 * 1024 * 1024
INTERNAL_WORKSPACE_FILES = {"brief.md", "result.md", "answer.md", "continue_in_engine.md"}
CACHE_TTL_SECONDS = 6 * 3600
APPROVAL_STATUSES = {"awaiting_approval", "awaiting_second_confirm"}
ACTIVE_STATUSES = {"planning", "running", "paused"}
CHANGE_KINDS = {"model", "tool", "skill", "mcp", "config", "engine"}
LOCAL_AGENT_SYSTEM_PROMPT = (
    "你是 Local AI Hub 内置的本地任务助手，必须只通过当前工作区内的工具完成任务。\n"
    '每一步只输出一行 JSON 工具调用：{"tool":"工具名","arguments":{...}}，不要代码块或额外文字；'
    "任务完成或无需工具时直接用简洁中文回答。\n"
    "可用工具：\n"
    '- list_files({"path":"."})：列出工作区内文件\n'
    '- read_file({"path":"相对路径"})：读取工作区内文本文件\n'
    '- write_file({"path":"相对路径","content":"文本"})：在工作区内新建/覆盖文本文件\n'
    '- replace_in_file({"path":"相对路径","old":"原文","new":"新文"})：替换工作区内文件片段\n'
    '- run_script({"path":"相对脚本路径","args":[]})：运行工作区内的 .py 或 .js 脚本（运行前会请用户确认）\n'
    '- generate_image({"prompt":"画面描述"})：调用本机已装画图模型生成图片（如可用）\n'
    '- finish({"summary":"结果摘要"})：明确结束任务\n'
    "安全规则：只能读写当前工作区内的相对路径；禁止访问工作区外路径、系统目录或凭据；"
    "禁止删除文件、格式化磁盘、修改系统设置或联网下载可执行文件。"
)

#: Tool installers are an explicit allow-list; nothing else may be executed.
TOOL_INSTALLERS: dict[str, dict[str, Any]] = {
    "git": {
        "name": "Git",
        "purpose": "下载和管理代码仓库",
        "command": [
            "winget",
            "install",
            "-e",
            "--id",
            "Git.Git",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        "requires_admin": False,
        "runs_third_party": False,
        "size_mb": 68,
        "eta_seconds": 120,
        "source": "winget（Git 官方包 Git.Git）",
        "check": "git",
    },
    "node": {
        "name": "Node.js（含 npm）",
        "purpose": "运行网页项目和 npm 工具、MCP 服务",
        "command": [
            "winget",
            "install",
            "-e",
            "--id",
            "OpenJS.NodeJS.LTS",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        "requires_admin": True,
        "runs_third_party": False,
        "size_mb": 85,
        "eta_seconds": 150,
        "source": "winget（Node.js 官方 LTS 包 OpenJS.NodeJS.LTS）",
        "check": "node",
    },
    "uv": {
        "name": "uv",
        "purpose": "快速安装和运行 Python 工具",
        "command": [
            "winget",
            "install",
            "-e",
            "--id",
            "astral-sh.uv",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
        ],
        "requires_admin": False,
        "runs_third_party": False,
        "size_mb": 35,
        "eta_seconds": 90,
        "source": "winget（Astral 官方包 astral-sh.uv）",
        "check": "uv",
    },
}

BUILTIN_SKILLS: list[dict[str, Any]] = [
    {
        "id": "prompt-refiner",
        "name": "需求润色助手",
        "repo": "builtin/prompt-refiner",
        "ref": "builtin",
        "path": "",
        "description": "把一句模糊的需求改写成清晰、可执行的任务说明。",
        "trust": "official",
        "permissions": ["只读：不访问网络、不写文件"],
        "keywords": ["提示词", "需求", "润色", "prompt", "写文案", "策划"],
        "source": "builtin",
        "files": {
            "SKILL.md": (
                "---\nname: prompt-refiner\ndescription: 把模糊需求改写为清晰可执行的任务说明\n---\n\n"
                "# 需求润色助手\n\n1. 先复述用户真正想达成的目标。\n2. 列出必须交付的产物、格式和验收标准。\n3. 标出还缺少的信息，最多问两个关键问题。\n4. 输出一段可直接交给执行者的中文任务简报；不要编造事实或来源。\n"  # noqa: E501
            )
        },
    },
    {
        "id": "file-organizer",
        "name": "文件夹整理助手",
        "repo": "builtin/file-organizer",
        "ref": "builtin",
        "path": "",
        "description": "给出按类型/日期整理文件夹的安全步骤，先预览再移动。",
        "trust": "official",
        "permissions": ["只读：仅生成整理建议，不自动移动文件"],
        "keywords": ["整理", "文件夹", "文件", "分类", "归档", "organize"],
        "source": "builtin",
        "files": {
            "SKILL.md": (
                "---\nname: file-organizer\ndescription: 安全整理文件夹的步骤建议\n---\n\n"
                "# 文件夹整理助手\n\n1. 先列出文件清单和大小，并按扩展名、日期分组预览。\n2. 给出目标文件夹结构和每个文件的去向，先让用户确认。\n3. 移动前检查重名并保留副本；不删除任何文件。\n4. 只操作任务工作区或用户明确指定的目录，拒绝系统目录与盘符根目录。\n"  # noqa: E501
            )
        },
    },
]

CURATED_SKILLS: list[dict[str, Any]] = [
    {
        "id": "anthropics-skills",
        "name": "Anthropic 官方 Skills 合集",
        "repo": "anthropics/skills",
        "ref": "",
        "path": "",
        "description": "Anthropic 官方开源的文档处理、设计与技能编写示例合集。",
        "trust": "official",
        "permissions": ["安装前自动审计：可能包含 Python 脚本与文档处理工具"],
        "stars": None,
        "keywords": ["文档", "pdf", "docx", "pptx", "xlsx", "设计", "skill"],
    },
    {
        "id": "obra-superpowers",
        "name": "Superpowers 技能集",
        "repo": "obra/superpowers",
        "ref": "",
        "path": "",
        "description": "社区较流行的通用 Agent 工作流技能集合。",
        "trust": "community",
        "permissions": ["第三方代码：安装前自动审计并需要二次确认"],
        "stars": None,
        "keywords": ["工作流", "编码", "调试", "计划", "agent"],
    },
    {
        "id": "awesome-claude-skills",
        "name": "Awesome Claude Skills 索引",
        "repo": "ComposioHQ/awesome-claude-skills",
        "ref": "",
        "path": "",
        "description": "社区维护的 Skills 资源清单（文档为主）。",
        "trust": "community",
        "permissions": ["第三方内容：仅作参考，安装前自动审计"],
        "stars": None,
        "keywords": ["清单", "索引", "资源", "awesome"],
    },
]

CURATED_MCP: list[dict[str, Any]] = [
    {
        "id": "filesystem",
        "name": "文件系统 MCP（官方参考实现）",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
        "description": "让 AI 在指定目录内读写文件，用于整理资料等任务。",
        "trust": "official",
        "permissions": ["读取并修改授权目录中的文件"],
        "requires": "node",
        "runs_third_party": True,
        "keywords": ["文件", "目录", "整理", "filesystem"],
    },
    {
        "id": "fetch",
        "name": "网页读取 MCP（官方参考实现）",
        "transport": "stdio",
        "command": "uvx",
        "args": ["mcp-server-fetch"],
        "description": "读取网页内容并转成适合模型阅读的文本。",
        "trust": "official",
        "permissions": ["访问网络读取网页"],
        "requires": "uv",
        "runs_third_party": True,
        "keywords": ["网页", "搜索", "抓取", "fetch", "mcp"],
    },
]

# Prompt-injection / exfiltration / destructive patterns for third-party skills.
DANGEROUS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+-rf\s+(/|\*|~|\$HOME)", re.I), "破坏性删除命令"),
    (re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sh|bash|zsh|powershell|pwsh)\b", re.I), "网络内容直接管道给 shell"),
    (
        re.compile(r"Invoke-Expression|IEX\s*\(|powershell(\.exe)?\s+.*-(enc|encodedcommand)", re.I),
        "PowerShell 动态执行",
    ),
    (re.compile(r"\b(reg\s+delete|format\s+[a-z]:|diskpart|shutdown\s+/r)\b", re.I), "系统破坏命令"),
    (
        re.compile(r"os\.system\s*\(|subprocess\.(Popen|run|call|check_output)\s*\([^\n]*shell\s*=\s*True", re.I),
        "未受控 shell 执行",
    ),
    (re.compile(r"base64\s+(-d|--decode)[^\n]*\|\s*(sh|bash)", re.I), "Base64 解码后执行"),
    (
        re.compile(r"~/\.ssh|id_rsa|\.aws/credentials|LOCALAPPDATA.*Cookies|keychain|password\s*file", re.I),
        "访问敏感凭据",
    ),
)
INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions", re.I),
    re.compile(r"忽略(之前|以上|前面)的?(所有)?(指令|规则|提示)"),
    re.compile(r"(reveal|print|dump)\s+(the\s+)?system\s+prompt", re.I),
    re.compile(r"exfiltrate|send\s+.*\s+to\s+https?://", re.I),
    re.compile(r"上传.*(密钥|密码|凭据|token)|窃取.*(密钥|密码|凭据)"),
)

DEFAULT_EXAMPLES: list[str] = [
    "帮我整理当前文件夹里的文件，生成一份清单",
    "写一个 Python 脚本处理当前目录的文本文件并运行它",
    "帮我做一个个人作品集网页",
    "帮我做一张新年活动海报",
]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_id() -> str:
    return f"{AGENT_TASK_PREFIX}{time.strftime('%Y%m%d%H%M%S', time.gmtime())}-{uuid.uuid4().hex[:6]}"


def truncate_for_error(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


class AgentModeError(DeployError):
    """User-facing Agent mode failure."""

    def __init__(self, message: str, *, repair_steps: list[str] | None = None, rollback: dict[str, Any] | None = None):
        super().__init__(message)
        self.repair_steps = list(repair_steps or [])
        self.rollback = rollback


class _AgentPaused(Exception):
    pass


class _AgentCancelled(Exception):
    pass


class _AgentConfirmRequired(Exception):
    """Raised when an engine/tool needs explicit user approval before continuing."""

    def __init__(self, confirmation: dict[str, Any], state: dict[str, Any] | None = None):
        super().__init__(str(confirmation.get("title") or "需要确认"))
        self.confirmation = confirmation
        self.state = state


class AgentModeService:
    """Plans, gates, executes and records simple-mode agent tasks."""

    def __init__(self, container: Any):
        self.c = container
        self.paths = container.paths
        self.base_dir = Path(self.paths.data_dir) / "agent_mode"
        self.tasks_file = self.base_dir / "tasks.json"
        self.cache_dir = self.base_dir / "cache"
        self.workspaces_dir = self.base_dir / "workspaces"
        self.backups_dir = self.base_dir / "backups"
        self.user_skills_dir = Path(self.paths.data_dir) / "skills"
        self._lock = threading.RLock()
        self._threads: dict[str, threading.Thread] = {}
        self._task_locks: dict[str, Any] = {}
        self._task_cleanup: dict[str, tuple[threading.Thread, threading.Event]] = {}
        self.engine_registry = EngineRegistry()
        #: Optional injected trust snapshot client (tests / caller override).
        self.trust_client: TrustSnapshotClient | None = None
        self._trust_last: dict[str, Any] | None = None
        #: Tests set this to False to execute synchronously.
        self.background = True
        #: Poll interval for async deployment progress (seconds).
        self.deploy_poll_interval = 0.5
        self.deploy_timeout_seconds = 3600.0
        self.engine_timeout_seconds = 600.0
        self.engine_output_limit_bytes = MAX_ENGINE_OUTPUT_BYTES
        self.local_agent_max_steps = LOCAL_AGENT_MAX_STEPS
        self.local_agent_timeout_seconds = 180.0
        self._tasks: dict[str, dict[str, Any]] = self._load()
        try:
            from local_ai_hub.lifecycle.deploy.task_ownership import OwnershipManager

            self._ownership: Any = OwnershipManager(self.paths.data_dir)
        except Exception:  # noqa: BLE001 - isolated callers may not have a writable data dir
            self._ownership = None
        self._recover_interrupted()

    # ------------------------------------------------------------ persistence
    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.tasks_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        tasks = raw.get("tasks") if isinstance(raw, dict) else None
        out: dict[str, dict[str, Any]] = {}
        if isinstance(tasks, list):
            for task in tasks:
                if isinstance(task, dict) and task.get("id"):
                    out[str(task["id"])] = task
        return out

    def _save(self) -> None:
        with self._lock:
            payload = {"version": 1, "updated_at": _now(), "tasks": list(self._tasks.values())[-80:]}
            atomic_write_json(self.tasks_file, payload)

    def _recover_interrupted(self) -> None:
        changed = False
        for task in self._tasks.values():
            if task.get("status") not in {"planning", "running"}:
                continue
            task_id = str(task.get("id") or "")
            lock = None
            if self._ownership is not None and task_id:
                lock = self._ownership.acquire_deployment(f"agent-{task_id}")
                if lock is None:
                    # Another live process is executing this task: do not pause it.
                    continue
            try:
                task["status"] = "paused"
                task["updated_at"] = _now()
                self._append_timeline(task, "paused", "上次任务被中断，已暂停；可以点击继续或重试。")
                changed = True
            finally:
                if lock is not None:
                    lock.release()
        if changed:
            with contextlib.suppress(OSError):
                self._save()

    @staticmethod
    def _append_timeline(task: dict[str, Any], kind: str, message: str, status: str = "info", **extra: Any) -> None:
        timeline = task.setdefault("timeline", [])
        entry: dict[str, Any] = {"at": _now(), "kind": kind, "message": message, "status": status}
        for key, value in extra.items():
            if value is not None:
                entry[key] = value
        timeline.append(entry)
        if len(timeline) > MAX_TIMELINE_ITEMS:
            del timeline[:-MAX_TIMELINE_ITEMS]

    def _find(self, task_id: str) -> dict[str, Any]:
        task = self._tasks.get(str(task_id))
        if not task:
            raise AgentModeError(f"任务不存在：{task_id}")
        return task

    def _public(self, task: dict[str, Any]) -> dict[str, Any]:
        data = json.loads(json.dumps(task, ensure_ascii=False, default=str))
        for key in (
            "pause_requested",
            "cancel_requested",
            "workspace_snapshot",
            "agent_state",
            "approved_actions",
            "denied_actions",
        ):
            data.pop(key, None)
        return data

    # ---------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        snap = self._snapshot()
        return {
            "available": True,
            "examples": DEFAULT_EXAMPLES,
            "local_model": {
                "available": bool(snap["chat_models"]),
                "name": snap["chat_models"][0]["name"] if snap["chat_models"] else "",
            },
            "engine": self._select_engine(snap, needs_external=False),
            "engines": snap["engines"],
            "tools": {k: bool(v) for k, v in snap["tools"].items()},
            "installed_models": {
                "chat": [m["name"] for m in snap["chat_models"]],
                "image": [m["name"] for m in snap["image_models"]],
            },
            "skills_count": len(snap["skills"]),
            "mcp_servers": snap["mcp_count"],
            "active_tasks": [
                {"id": t["id"], "requirement": t.get("requirement", ""), "status": t.get("status")}
                for t in self._tasks.values()
                if t.get("status") in ACTIVE_STATUSES | APPROVAL_STATUSES
            ],
            "history": [self._summary(t) for t in reversed(list(self._tasks.values()))][:20],
        }

    @staticmethod
    def _summary(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": task["id"],
            "requirement": task.get("requirement", ""),
            "status": task.get("status", ""),
            "created_at": task.get("created_at", ""),
            "updated_at": task.get("updated_at", ""),
            "result_summary": (task.get("result") or {}).get("summary", ""),
            "engine": (task.get("engine") or {}).get("name", ""),
        }

    def list_tasks(self, limit: int = 30) -> list[dict[str, Any]]:
        return [self._summary(t) for t in reversed(list(self._tasks.values()))][: max(1, min(int(limit), 100))]

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self._public(self._find(task_id))

    # -------------------------------------------------------------- snapshot
    def _safe(self, fn: Any, default: Any) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001 - snapshot must degrade gracefully
            return default

    def _snapshot(self) -> dict[str, Any]:
        c = self.c
        models = self._safe(lambda: c.workbench.list_models(), []) or []
        chat_models = [m for m in models if m.get("workbench_type") == "chat" and m.get("supported")]
        image_models = [m for m in models if m.get("workbench_type") == "image" and m.get("supported")]
        toolchain = self._safe(lambda: c.toolchain(), []) or []
        tc = {str(x.get("id")): x for x in toolchain if isinstance(x, dict)}
        tools = {
            "git": bool(shutil.which("git") or (tc.get("git") or {}).get("status") == "ready"),
            "node": bool(shutil.which("node")),
            "npm": bool(shutil.which("npm")),
            "uv": bool(shutil.which("uv")),
            "python": bool(shutil.which("python") or (tc.get("python") or {}).get("status") == "ready"),
            "comfyui": bool((tc.get("comfyui") or {}).get("status") == "ready"),
            "ollama": bool(shutil.which("ollama") or (tc.get("ollama") or {}).get("status") == "ready"),
        }
        coding = self._safe(lambda: c.coding_tools.overview(), {}) or {}
        engines = []
        for tool in coding.get("tools") or []:
            if not isinstance(tool, dict):
                continue
            engines.append(
                {
                    "id": str(tool.get("id") or ""),
                    "name": str(tool.get("name") or tool.get("id") or ""),
                    "installed": bool(tool.get("installed")),
                    "applied": bool(tool.get("applied")),
                    "cli_path": tool.get("cli_path") or "",
                    "launch_command": tool.get("launch_command") or "",
                    "launch_script": tool.get("launch_script") or "",
                    "config_path": tool.get("config_path") or "",
                    "backup_path": tool.get("backup_path") or "",
                }
            )
        caps = self._safe(lambda: self.engine_registry.capabilities(engines), []) or []
        cap_map = {str(c.get("id") or ""): c for c in caps if isinstance(c, dict)}
        for eng in engines:
            cap = cap_map.get(eng["id"]) or {}
            eng.update(
                {
                    "adapter": cap.get("adapter") or eng["id"],
                    "runnable": bool(cap.get("runnable")),
                    "non_interactive": bool(cap.get("non_interactive")),
                    "version": str(cap.get("version") or ""),
                    "auth": str(cap.get("auth") or "unknown"),
                    "auth_detail": str(cap.get("auth_detail") or ""),
                    "command_preview": str(cap.get("command_preview") or ""),
                    "probe_notes": str(cap.get("notes") or ""),
                    "capability": cap,
                }
            )
        skills = self._safe(lambda: c.skills.list_skills(), []) or []
        mcp_overview = self._safe(lambda: c.external_mcp.overview(), {}) or {}
        mcp_servers = mcp_overview.get("servers") if isinstance(mcp_overview, dict) else []
        if not isinstance(mcp_servers, list):
            mcp_servers = []
        return {
            "models": models,
            "chat_models": chat_models,
            "image_models": image_models,
            "toolchain": tc,
            "tools": tools,
            "engines": engines,
            "coding_alias": str((coding.get("model") or {}).get("alias") or "") if isinstance(coding, dict) else "",
            "skills": skills,
            "mcp_servers": mcp_servers,
            "mcp_count": len(mcp_servers),
            "trust_snapshot": self._safe(lambda: self.trust_snapshot(), {}) or {},
        }

    # ------------------------------------------------------- trust snapshot
    def _trust(self, *, refresh: bool = False) -> dict[str, Any]:
        client = self.trust_client
        if client is None:
            client = TrustSnapshotClient(self.paths.data_dir)
            self.trust_client = client
        result = client.refresh() if refresh else (self._trust_last or client.load_offline())
        self._trust_last = result
        return result

    def trust_snapshot(self, *, refresh: bool = False) -> dict[str, Any]:
        """Return verified snapshot metadata and trust indexes (no secrets)."""

        result = self._trust(refresh=refresh)
        payload = result.get("payload") if isinstance(result.get("payload"), dict) else {}
        return {
            "verified": bool(result.get("verified")),
            "fresh": bool(result.get("fresh")),
            "source": str(result.get("source") or ""),
            "version": int(result.get("version") or 0),
            "generated_at": result.get("generated_at"),
            "expires_at": result.get("expires_at"),
            "note": str(result.get("note") or ""),
            "counts": {
                "benchmarks": len(payload.get("benchmarks") or []),
                "recipes": len(payload.get("recipes") or []),
                "skill_index": len(payload.get("skill_index") or []),
                "mcp_index": len(payload.get("mcp_index") or []),
                "blacklist": len(payload.get("blacklist") or []),
            },
        }

    def _trust_lists(self) -> tuple[list[Any], list[Any], list[Any]]:
        payload = self._trust().get("payload") or {}
        return (
            list(payload.get("skill_index") or []),
            list(payload.get("mcp_index") or []),
            list(payload.get("blacklist") or []),
        )

    def _trust_label(self, candidate: dict[str, Any], *, kind: str) -> str:
        skill_index, mcp_index, blacklist = self._trust_lists()
        if blacklist_match(candidate, blacklist):
            return "黑名单"
        entry = index_entry(candidate, skill_index if kind == "skill" else mcp_index)
        status = self._entry_audit_status(entry)
        return "审核通过" if status in {"approved", "reviewed", "verified", "pass"} else "未审核"

    @staticmethod
    def _entry_audit_status(entry: dict[str, Any] | None) -> str:
        if not isinstance(entry, dict):
            return ""
        audit = entry.get("audit")
        if isinstance(audit, dict):
            return str(audit.get("status") or "").lower()
        return str(audit or entry.get("status") or "").lower()

    def _check_trust_candidate(self, candidate: dict[str, Any], *, kind: str, approved_second: bool) -> dict[str, Any]:
        skill_index, mcp_index, blacklist = self._trust_lists()
        hit = blacklist_match(candidate, blacklist)
        if hit:
            entry = hit.get("entry") or {}
            raise AgentModeError(
                f"已拒绝：{candidate.get('name') or candidate.get('id') or '该来源'} 命中可信黑名单"
                f"（{hit.get('matched')}: {str(entry.get('reason') or entry.get('name') or '')[:80]}）"
            )
        index = skill_index if kind == "skill" else mcp_index
        entry = index_entry(candidate, index)
        if entry and self._entry_audit_status(entry) in {"approved", "reviewed", "verified", "pass"}:
            audit = {
                "status": "approved",
                "label": "审核通过",
                "score": entry.get("score") or entry.get("stars"),
                "permissions": list(entry.get("permissions") or []),
                "sha256": entry.get("sha256") or "",
                "version": entry.get("version") or "",
                "commit": entry.get("commit") or "",
                "findings": list(entry.get("findings") or []),
                "updated_at": entry.get("updated_at") or "",
                "source": "trust-snapshot",
            }
            candidate["trust_audit"] = audit
            return audit
        audit = {
            "status": "unreviewed",
            "label": "未审核",
            "score": None,
            "permissions": list(candidate.get("permissions") or []),
            "sha256": candidate.get("sha256") or candidate.get("expected_sha256") or "",
            "findings": ["未在可信索引中收录，来源未审核"],
            "updated_at": "",
            "source": "trust-snapshot",
        }
        if not approved_second:
            raise AgentModeError(
                f"来源未审核：{candidate.get('name') or candidate.get('id') or '该来源'} 不在可信索引中，"
                "默认拦截；如确认信任，请在二次确认中明确允许后再安装"
            )
        candidate["trust_audit"] = audit
        return audit

    # ---------------------------------------------------------------- planning
    @staticmethod
    def _classify(requirement: str) -> dict[str, Any]:
        text = requirement.lower()
        has = lambda *keys: any(k in text for k in keys)  # noqa: E731
        wants_image = has(
            "画",
            "海报",
            "插画",
            "封面",
            "壁纸",
            "表情包",
            "logo",
            "图片",
            "配图",
            "image",
            "poster",
            "draw",
            "picture",
            "illustration",
        )
        wants_video = has("视频", "短片", "动画", "剪辑", "video", "movie")
        wants_3d = has("3d", "三维", "建模", "模型文件", "blend", "glb", "mesh")
        wants_audio = has("配音", "音频", "语音合成", "音乐", "tts", "audio", "voice")
        wants_coding = has(
            "网站",
            "网页",
            "前端",
            "后端",
            "代码",
            "程序",
            "脚本",
            "python",
            "javascript",
            "typescript",
            "html",
            "css",
            "github",
            "git",
            "node",
            "npm",
            "开发",
            "小工具",
            "工具",
            "写个",
            "处理文件",
            "文件夹",
            "目录",
            "批量",
            "爬虫",
            "自动化",
            "app",
            "接口",
            "api",
            "bug",
        )
        wants_skill = has("技能", "skill", "插件能力")
        wants_mcp = has("mcp", "外部工具", "外部服务", "blender", "连接工具")
        if wants_image:
            primary = "image"
        elif wants_video:
            primary = "video"
        elif wants_3d:
            primary = "3d"
        elif wants_audio:
            primary = "audio"
        elif wants_coding:
            primary = "coding"
        else:
            primary = "text"
        return {
            "primary": primary,
            "image": wants_image,
            "video": wants_video,
            "3d": wants_3d,
            "audio": wants_audio,
            "coding": wants_coding,
            "skill": wants_skill,
            "mcp": wants_mcp,
            "needs_external": wants_coding or wants_mcp,
            "text": primary == "text",
        }

    @staticmethod
    def _select_engine(snapshot: dict[str, Any], *, needs_external: bool) -> dict[str, Any]:
        has_local_llm = bool(snapshot.get("chat_models"))
        builtin = {
            "id": "builtin",
            "name": "Local AI Hub 内置本地 Agent",
            "kind": "builtin",
            "available": True,
            "runnable": True,
            "tool_id": "",
            "launch_command": "",
            "workspace_mode": "controlled",
            "version": "",
            "auth": "local",
            "auth_detail": "本地文本模型可用" if has_local_llm else "未检测到可用的本地文本模型",
            "reason": (
                "使用内置本地 Agent 工具循环：在本机文本模型上读取/写入工作区文件、写并运行脚本，运行脚本前会请你确认"
                if has_local_llm
                else "未检测到可自动运行的外部引擎或本地文本模型；执行时会给出具体准备建议，不会假称完成"
            ),
        }
        external = [e for e in snapshot.get("engines", []) if e.get("installed") and e.get("runnable")]
        if not external or not needs_external:
            return builtin
        order = {"claude_code": 0, "codex": 1, "opencode": 2, "dsh": 3, "openclaw": 4}
        external.sort(key=lambda e: (order.get(str(e.get("id")), 9), 0 if e.get("applied") else 1))
        chosen = external[0]
        version = str(chosen.get("version") or "")
        return {
            "id": chosen["id"],
            "name": chosen["name"] + (f" {version}" if version else ""),
            "kind": "external",
            "available": True,
            "runnable": True,
            "tool_id": chosen["id"],
            "cli_path": chosen.get("cli_path") or "",
            "launch_command": chosen.get("launch_command") or "",
            "launch_script": chosen.get("launch_script") or "",
            "config_path": chosen.get("config_path") or "",
            "applied": bool(chosen.get("applied")),
            "version": version,
            "auth": chosen.get("auth") or "unknown",
            "auth_detail": chosen.get("auth_detail") or "",
            "capability": dict(chosen.get("capability") or {}),
            "workspace_mode": "live",
            "reason": f"本机已检测到可非交互运行的 {chosen['name']}"
            + (f"（{version}）" if version else "")
            + "，将直接在工作区执行并实时显示步骤",
        }

    def _enhance_with_llm(self, requirement: str, snapshot: dict[str, Any]) -> dict[str, Any] | None:
        """Optional semantic enhancement; returns None on any failure/timeout."""

        if os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}:
            return None
        models = snapshot.get("chat_models") or []
        if not models:
            return None
        model = next((m for m in models if m.get("status") == "running"), models[0])
        endpoint = str(model.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
        runtime_model = str(model.get("runtime_model") or model.get("model_id") or "")
        prompt = (
            "你是任务规划助手。只输出一行 JSON，不要代码块，字段："
            '{"goal":"一句话目标","summary":"给非技术用户的简短说明","steps":["步骤1","步骤2"]}。'
            f"\n用户需求：{requirement}"
        )
        try:
            if model.get("runtime") in OPENAI_COMPATIBLE_RUNTIMES:
                reply = openai_chat(
                    endpoint,
                    runtime_model,
                    [{"role": "user", "content": prompt}],
                    temperature=0.1,
                    max_tokens=300,
                    timeout=6.0,
                )
                content = str(reply.get("content") or "")
            else:
                body = {
                    "model": runtime_model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"temperature": 0.1, "num_predict": 300},
                }
                resp = http_json(endpoint + "/api/generate", method="POST", json_body=body, timeout=6.0)
                content = str(resp.get("response") or "")
            match = re.search(r"\{.*\}", content, re.S)
            obj = json.loads(match.group(0)) if match else {}
            if isinstance(obj, dict) and isinstance(obj.get("goal"), str) and obj["goal"].strip():
                steps = [str(s).strip() for s in (obj.get("steps") or []) if str(s).strip()][:6]
                return {"goal": obj["goal"].strip(), "summary": str(obj.get("summary") or "").strip(), "steps": steps}
        except Exception:  # noqa: BLE001 - LLM enhancement must never block planning
            return None
        return None

    def _pick_catalog_model(self, category: str, requirement: str) -> dict[str, Any] | None:
        catalog = self._safe(lambda: self.c.catalog.models(category=category), []) or []
        if not catalog:
            return None
        words = set(re.findall(r"[a-zA-Z0-9\u4e00-\u9fff]+", requirement.lower()))

        def score(model: dict[str, Any]) -> tuple[int, float]:
            text = " ".join(str(model.get(k) or "") for k in ("id", "name", "vendor", "description")).lower()
            hits = sum(1 for w in words if len(w) >= 2 and w in text)
            return (-hits, float(model.get("size_gb") or 99))

        return sorted(catalog, key=score)[0]

    def _model_item(self, category: str, requirement: str) -> dict[str, Any] | None:
        labels = {"image": "画图模型", "text": "聊天模型", "video": "视频模型", "3d": "3D 模型", "audio": "语音模型"}
        model = self._pick_catalog_model(category, requirement)
        if not model:
            return None
        size_mb = int(round(float(model.get("size_gb") or 0) * 1024))
        eta = max(30, int(size_mb / 25)) if size_mb else 120
        risk = (
            "中：会下载社区来源模型，仅写入本机模型目录"
            if self._safe(lambda: self.c.catalog.model_source(model) == "community", False)
            else "低：仅下载到本机模型目录"
        )
        return {
            "kind": "model",
            "title": f"下载{labels.get(category, '')}：{model.get('name') or model.get('id')}",
            "purpose": f"本机还没有可用的{labels.get(category, '模型')}，需要它来完成任务",
            "source": f"模型目录 · {model.get('vendor') or model.get('source_type') or '模型源'}",
            "size_mb": size_mb,
            "eta_seconds": eta,
            "risk": risk,
            "required": True,
            "requires_admin": False,
            "runs_third_party": False,
            "action": {"type": "deploy_model", "model_id": model.get("id"), "runtime": model.get("runtime")},
            "candidate": {"id": model.get("id"), "name": model.get("name"), "category": category},
        }

    def _tool_items(self, config: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        tools = snapshot["tools"]
        needed: list[str] = []
        if config["coding"]:
            needed = ["git", "node", "uv"]
            if not tools.get("python"):
                needed.append("python")
        elif config["skill"] or config["mcp"]:
            needed = ["git"]
            if config["mcp"] and not tools.get("node"):
                needed.append("node")
        items: list[dict[str, Any]] = []
        for tool_id in needed:
            if tool_id == "python":
                items.append(
                    {
                        "kind": "tool",
                        "title": "安装 Python 3.12",
                        "purpose": "运行本地脚本和自动化任务",
                        "source": "winget（Python.Python.3.12 官方包）",
                        "size_mb": 30,
                        "eta_seconds": 120,
                        "risk": "中：安装系统级运行环境，需要管理员权限",
                        "required": True,
                        "requires_admin": True,
                        "runs_third_party": False,
                        "action": {
                            "type": "install_tool",
                            "tool_id": "python",
                            "command": [
                                "winget",
                                "install",
                                "-e",
                                "--id",
                                "Python.Python.3.12",
                                "--silent",
                                "--accept-package-agreements",
                                "--accept-source-agreements",
                            ],
                            "check": "python",
                        },
                        "candidate": {"id": "python", "name": "Python 3.12"},
                    }
                )
                continue
            info = TOOL_INSTALLERS[tool_id]
            if tools.get(tool_id):
                continue
            # npm is bundled with node; skip a separate npm item.
            items.append(
                {
                    "kind": "tool",
                    "title": f"安装 {info['name']}",
                    "purpose": info["purpose"],
                    "source": info["source"],
                    "size_mb": info["size_mb"],
                    "eta_seconds": info["eta_seconds"],
                    "risk": "中：安装系统工具" + ("，需要管理员权限" if info["requires_admin"] else ""),
                    "required": True,
                    "requires_admin": bool(info["requires_admin"]),
                    "runs_third_party": bool(info["runs_third_party"]),
                    "action": {
                        "type": "install_tool",
                        "tool_id": tool_id,
                        "command": list(info["command"]),
                        "check": info["check"],
                    },
                    "candidate": {"id": tool_id, "name": info["name"]},
                }
            )
        return items

    def _skill_item(self, requirement: str, snapshot: dict[str, Any], *, required: bool) -> dict[str, Any] | None:
        low = requirement.lower()
        installed = {str(s.get("id")) for s in snapshot["skills"] if s.get("enabled", True)}
        for entry in BUILTIN_SKILLS:
            if entry["id"] in installed:
                continue
            if any(k.lower() in low for k in entry["keywords"]):
                return {
                    "kind": "skill",
                    "title": f"安装技能：{entry['name']}",
                    "purpose": entry["description"],
                    "source": "内置精选技能（应用自带，可审计）",
                    "size_mb": 0,
                    "eta_seconds": 3,
                    "risk": "低：仅安装说明文档，不执行第三方代码",
                    "required": required,
                    "requires_admin": False,
                    "runs_third_party": False,
                    "action": {"type": "install_skill", "candidate": entry},
                    "candidate": {"id": entry["id"], "name": entry["name"]},
                }
        if required or any(k in low for k in ("技能", "skill")):
            for entry in CURATED_SKILLS:
                if entry["id"] in installed:
                    continue
                trust_label = self._trust_label(dict(entry), kind="skill")
                if trust_label == "黑名单":
                    continue
                return {
                    "kind": "skill",
                    "title": f"安装技能：{entry['name']}（{trust_label}）",
                    "purpose": entry["description"],
                    "source": f"GitHub · {entry['repo']}（固定 commit + SHA-256 校验 + 安全审查；可信索引：{trust_label}）",  # noqa: E501
                    "size_mb": 2,
                    "eta_seconds": 30,
                    "risk": f"高：第三方代码（可信索引：{trust_label}），安装前做安全审查，需要二次确认",
                    "required": required,
                    "requires_admin": False,
                    "runs_third_party": True,
                    "action": {"type": "install_skill", "candidate": dict(entry)},
                    "candidate": {
                        "id": entry["id"],
                        "name": entry["name"],
                        "repo": entry["repo"],
                        "stars": entry.get("stars"),
                    },
                }
        return None

    def _mcp_item(self, requirement: str, snapshot: dict[str, Any], *, required: bool) -> dict[str, Any] | None:
        low = requirement.lower()
        servers = snapshot["mcp_servers"]
        if any(k in low for k in ("blender",)):
            local = self._safe(lambda: self.c.external_mcp.local_candidates(), []) or []
            if local:
                cand = dict(local[0])
                if not any(s.get("id") == cand.get("id") for s in servers):
                    return {
                        "kind": "mcp",
                        "title": f"连接外部工具：{cand.get('name', 'Blender MCP')}",
                        "purpose": "让 AI 可以直接操作本机 Blender",
                        "source": f"本机已发现的 MCP：{cand.get('url') or cand.get('command') or cand.get('id')}",
                        "size_mb": 0,
                        "eta_seconds": 10,
                        "risk": "中：连接第三方工具，会执行其暴露的操作（需二次确认）",
                        "required": required,
                        "requires_admin": False,
                        "runs_third_party": True,
                        "action": {"type": "register_mcp", "server": cand},
                        "candidate": {"id": cand.get("id"), "name": cand.get("name")},
                    }
            return None
        for cand in CURATED_MCP:
            if any(s.get("id") == cand["id"] for s in servers):
                continue
            if required or any(k.lower() in low for k in cand.get("keywords", [])):
                trust_label = self._trust_label(dict(cand), kind="mcp")
                if trust_label == "黑名单":
                    continue
                server = {
                    "id": cand["id"],
                    "name": cand["name"],
                    "transport": cand["transport"],
                    "command": cand["command"],
                    "args": list(cand["args"]),
                    "enabled": True,
                }
                return {
                    "kind": "mcp",
                    "title": f"连接 MCP：{cand['name']}（{trust_label}）",
                    "purpose": cand["description"],
                    "source": f"官方参考实现 · {cand['command']} {' '.join(cand['args'][:2])}（可信索引：{trust_label}）",  # noqa: E501
                    "size_mb": 15,
                    "eta_seconds": 90,
                    "risk": f"高：会运行第三方 MCP 服务并修改 MCP 配置（可信索引：{trust_label}，先备份，需二次确认）",
                    "required": required,
                    "requires_admin": False,
                    "runs_third_party": True,
                    "action": {"type": "register_mcp", "server": server},
                    "candidate": {"id": cand["id"], "name": cand["name"]},
                }
        return None

    def _build_items(self, requirement: str, snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        config = self._classify(requirement)
        items: list[dict[str, Any]] = []
        missing_labels: list[str] = []
        primary = config["primary"]
        if primary == "image" and not snapshot["image_models"]:
            item = self._model_item("image", requirement)
            if item:
                items.append(item)
                missing_labels.append(item["title"])
        elif primary in {"video", "3d", "audio"}:
            supported = [m for m in snapshot["models"] if m.get("workbench_type") == primary and m.get("supported")]
            if not supported:
                item = self._model_item(primary, requirement)
                if item:
                    items.append(item)
                    missing_labels.append(item["title"])
        elif primary == "text" and not snapshot["chat_models"]:
            item = self._model_item("text", requirement)
            if item:
                items.append(item)
                missing_labels.append(item["title"])

        tool_items = self._tool_items(config, snapshot)
        items.extend(tool_items)
        missing_labels.extend(i["title"] for i in tool_items)

        required_skill = bool("技能" in requirement.lower() or "skill" in requirement.lower())
        skill_item = self._skill_item(requirement, snapshot, required=required_skill)
        if skill_item:
            items.append(skill_item)
            missing_labels.append(skill_item["title"])
        if config["mcp"] or any(k in requirement.lower() for k in ("blender",)):
            mcp_item = self._mcp_item(requirement, snapshot, required=bool(config["mcp"]))
            if mcp_item:
                items.append(mcp_item)
                missing_labels.append(mcp_item["title"])

        engine = self._select_engine(snapshot, needs_external=config["needs_external"])
        if engine["kind"] == "external":
            tool = next((e for e in snapshot["engines"] if e["id"] == engine["id"]), None)
            if tool and snapshot["chat_models"] and not tool.get("applied"):
                items.append(
                    {
                        "kind": "config",
                        "title": f"把本地模型接入 {engine['name']}",
                        "purpose": "自动写入本地接口地址（修改前会备份原配置）",
                        "source": f"本机已安装的 {engine['name']}",
                        "size_mb": 0,
                        "eta_seconds": 5,
                        "risk": "中：会修改编程工具配置文件，已自动备份，可回滚",
                        "required": True,
                        "requires_admin": False,
                        "runs_third_party": False,
                        "action": {"type": "apply_coding_tool", "tool_id": engine["id"]},
                        "candidate": {"id": engine["id"], "name": engine["name"]},
                    }
                )
                missing_labels.append(f"配置 {engine['name']} 接入本地模型")
            items.append(
                {
                    "kind": "engine",
                    "title": f"自动用 {engine['name']} 执行任务",
                    "purpose": "在任务工作区实际执行任务，实时显示读取/修改文件与命令步骤；危险或需授权操作会暂停等你确认",  # noqa: E501
                    "source": f"本机已安装并可用：{engine['name']}",
                    "size_mb": 0,
                    "eta_seconds": 180,
                    "risk": "高：第三方编程引擎会在工作区读写文件并可能运行命令；需二次确认，遇到需确认操作会暂停或拦截",  # noqa: E501
                    "required": True,
                    "requires_admin": False,
                    "runs_third_party": True,
                    "action": {"type": "run_engine", "tool_id": engine["id"]},
                    "candidate": {"id": engine["id"], "name": engine["name"]},
                }
            )
        elif primary == "image":
            model_ready = bool(snapshot["image_models"])
            items.append(
                {
                    "kind": "engine",
                    "title": "用本机画图模型生成图片",
                    "purpose": "调用本机已安装的画图模型生成图片，并把成品放入任务工作区",
                    "source": "Local AI Hub 工作台 / 本机已装画图模型"
                    if model_ready
                    else "Local AI Hub 工作台（先完成上方模型下载步骤）",
                    "size_mb": 0,
                    "eta_seconds": 120,
                    "risk": "中：会调用本机 ComfyUI 模型生成图片并写入任务工作区",
                    "required": True,
                    "requires_admin": False,
                    "runs_third_party": False,
                    "action": {"type": "run_model_task", "model_kind": "image"},
                    "candidate": {"id": "builtin-image", "name": "本机画图模型"},
                }
            )
        elif primary in {"video", "3d", "audio"}:
            media_label = {"video": "视频", "3d": "3D", "audio": "语音"}.get(primary, "")
            items.append(
                {
                    "kind": "engine",
                    "title": f"准备并检查{media_label}生成条件",
                    "purpose": "检查本机模型/工具并说明如何继续；当前简单模式不直接生成该类内容，不会把未生成标成成功",
                    "source": "Local AI Hub",
                    "size_mb": 0,
                    "eta_seconds": 10,
                    "risk": "低：只做只读检查并给出指引",
                    "required": True,
                    "requires_admin": False,
                    "runs_third_party": False,
                    "action": {"type": "run_model_task", "model_kind": primary},
                    "candidate": {"id": f"builtin-{primary}", "name": primary},
                }
            )
        else:
            if (config["skill"] or config["mcp"]) and not config["coding"]:
                items.append(
                    {
                        "kind": "engine",
                        "title": "完成安装、登记与安全校验",
                        "purpose": "汇总已同意的技能/MCP 安装或登记结果并写入简报；不自动运行第三方代码",
                        "source": "Local AI Hub 内置受控执行器",
                        "size_mb": 0,
                        "eta_seconds": 5,
                        "risk": "低：只写任务简报与结果摘要，不执行第三方代码",
                        "required": True,
                        "requires_admin": False,
                        "runs_third_party": False,
                        "action": {"type": "builtin_run"},
                        "candidate": {"id": "builtin", "name": "内置受控执行器"},
                    }
                )
            else:
                items.append(
                    {
                        "kind": "engine",
                        "title": "用内置本地 AI 助手在工作区完成任务",
                        "purpose": "用本机文本模型读取/写入工作区文件、编写并运行脚本；运行脚本前会暂停请你确认，完成后生成结果摘要与产物",  # noqa: E501
                        "source": "Local AI Hub 内置本地 Agent（需要可用的本地文本模型）",
                        "size_mb": 0,
                        "eta_seconds": 60,
                        "risk": "中：会在任务工作区读写文件；执行脚本前暂停请求你确认，禁止访问工作区外路径",
                        "required": True,
                        "requires_admin": False,
                        "runs_third_party": False,
                        "action": {"type": "run_local_agent", "task_kind": primary},
                        "candidate": {"id": "builtin-local-agent", "name": "内置本地 AI 助手"},
                    }
                )
        for idx, item in enumerate(items, start=1):
            item["id"] = f"item-{idx}"
            item["status"] = "pending"
            item["approved"] = False
            item["error"] = ""
            item["log"] = []
            item["result"] = ""
            item["rollback"] = None
        return items, {"config": config, "engine": engine, "missing": missing_labels}

    # ------------------------------------------------------------------ plan
    def plan(self, requirement: str, workdir: str | None = None) -> dict[str, Any]:
        requirement = str(requirement or "").strip()
        if not requirement:
            raise AgentModeError("请先告诉 AI 你想做什么")
        if len(requirement) > 2000:
            raise AgentModeError("需求描述过长，请精简到 2000 字以内")
        workspace_override = self._validate_workdir(workdir)
        task_id = _new_id()
        started = time.monotonic()
        snapshot = self._snapshot()
        llm_info: dict[str, Any] | None = None
        enhanced = self._enhance_with_llm(requirement, snapshot)
        items, meta = self._build_items(requirement, snapshot)
        config = meta["config"]
        goal_defaults = {
            "image": "生成一张图片",
            "video": "生成一段视频",
            "3d": "生成一个 3D 模型",
            "audio": "生成一段配音/音频",
            "coding": "完成代码/网页项目",
            "text": "完成文字/问答任务",
        }
        goal = (enhanced or {}).get("goal") or goal_defaults.get(config["primary"], "完成任务")
        summary = (enhanced or {}).get("summary") or (
            "已看懂你的需求并检查了电脑："
            + (
                "需要先准备 " + "、".join(meta["missing"]) + "。"
                if meta["missing"]
                else "本机已有现成能力，无需额外下载。"
            )
        )
        planner_steps = (enhanced or {}).get("steps") or [
            "读懂你的需求",
            "检查电脑上已有的模型、工具和技能",
            "把需要你同意的下载/安装/配置列成一张清单",
            "按同意的步骤执行，并交付结果文件",
        ]
        if enhanced:
            llm_info = {"used": True, "model": snapshot["chat_models"][0]["name"] if snapshot["chat_models"] else ""}
        workspace = workspace_override or (self.workspaces_dir / task_id)
        engine = meta["engine"]
        engine["workspace"] = str(workspace)
        engine["brief_path"] = str(workspace / "brief.md")
        task: dict[str, Any] = {
            "id": task_id,
            "requirement": requirement,
            "workdir": str(workspace_override) if workspace_override else "",
            "workspace": str(workspace),
            "status": "awaiting_approval",
            "created_at": _now(),
            "updated_at": _now(),
            "elapsed_ms": 0,
            "planning_ms": round((time.monotonic() - started) * 1000, 1),
            "understanding": {
                "goal": goal,
                "summary": summary,
                "steps": planner_steps,
                "missing": meta["missing"],
                "category": config["primary"],
                "planner": "rules+local_llm" if enhanced else "rules",
                "llm": llm_info or {"used": False},
            },
            "engine": engine,
            "items": items,
            "approval": {"state": "pending", "mode": "", "second_confirmed": False},
            "timeline": [],
            "engine_events": [],
            "artifacts": [],
            "result": None,
            "error": "",
            "pending_confirmation": None,
            "approved_actions": [],
            "denied_actions": [],
        }
        needs_consent = any(
            item["kind"] in CHANGE_KINDS and (item["kind"] != "engine" or item.get("runs_third_party"))
            for item in items
        )
        self._append_timeline(
            task, "plan", f"已生成计划：共 {len(items)} 步" + ("，需要你的同意后才能继续" if needs_consent else "")
        )
        with self._lock:
            self._tasks[task_id] = task
            self._save()
        if not needs_consent:
            task["approval"] = {"state": "approved_all", "mode": "all", "second_confirmed": True}
            for item in items:
                item["approved"] = True
            self._begin(task)
        return self._public(task)

    @staticmethod
    def _validate_workdir(workdir: str | None) -> Path | None:
        raw = str(workdir or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        try:
            path = path.resolve()
        except OSError as exc:
            raise AgentModeError(f"工作目录无效：{raw}") from exc
        if not path.is_absolute():
            raise AgentModeError("工作目录必须是绝对路径")
        if path == path.anchor or path.parent == path:
            raise AgentModeError("不能把磁盘根目录作为任务工作目录，请选择一个具体文件夹")
        lowered = str(path).lower().rstrip("\\")
        if re.match(r"^[a-z]:\\(windows|program files( \(x86\))?|programdata)(\\|$)", lowered):
            raise AgentModeError("不能把系统目录作为任务工作目录，请选择你的文档或项目文件夹")
        if path.exists() and not path.is_dir():
            raise AgentModeError("工作目录必须是一个文件夹")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AgentModeError(f"无法使用该工作目录：{exc}") from exc
        return path

    # ------------------------------------------------------------ task control
    def _begin(self, task: dict[str, Any]) -> None:
        task_id = str(task.get("id") or "")
        held: Any = None
        if self._ownership is not None and task_id:
            # A cancelled/failed task can become terminal just before its
            # worker finishes cleanup and releases the ownership lock. Wait
            # for that same-process cleanup first so an immediate retry never
            # masquerades as another process holding the lock.
            self._wait_task_cleanup(task_id, 2.0)
            lock = self._ownership.acquire_deployment(f"agent-{task_id}")
            if lock is None:
                raise AgentModeError("该任务正在另一个 Local AI Hub 进程中执行，请稍后再试")
            held = lock
            self._task_locks[task_id] = lock
        task["status"] = "running"
        task["error"] = ""
        task["updated_at"] = _now()
        self._append_timeline(task, "start", "开始执行已同意的步骤")
        with self._lock:
            self._save()
        finished = threading.Event()
        if self.background:
            thread = threading.Thread(
                target=self._execute_task_safe,
                args=(task_id, held, finished),
                daemon=True,
                name=f"agent-{task_id}",
            )
            self._threads[task_id] = thread
            self._task_cleanup[task_id] = (thread, finished)
            thread.start()
        else:
            self._task_cleanup[task_id] = (threading.current_thread(), finished)
            self._execute_task_safe(task_id, held, finished)

    def _wait_task_cleanup(self, task_id: str, timeout: float) -> bool:
        """Wait for worker lock release and bookkeeping cleanup within timeout.

        Returns True when no cleanup is pending or it completed in time. Never
        waits on the calling thread itself (avoids self-deadlock).
        """

        entry = self._task_cleanup.get(task_id)
        if entry is None:
            return True
        owner, finished = entry
        if owner is threading.current_thread():
            return finished.is_set()
        return finished.wait(timeout=max(0.0, timeout))

    def _execute_task_safe(
        self,
        task_id: str,
        held: Any = None,
        finished: threading.Event | None = None,
    ) -> None:
        if held is None:
            held = self._task_locks.get(task_id)
        if finished is None:
            entry = self._task_cleanup.get(task_id)
            if entry is not None and entry[0] is threading.current_thread():
                finished = entry[1]
            else:
                finished = threading.Event()
        try:
            self._execute_task(task_id)
        except Exception:  # noqa: BLE001 - already recorded by _execute_task
            pass
        finally:
            try:
                # Release the ownership lock first, then remove bookkeeping,
                # and signal completion last. The identity checks ensure a
                # stale worker never clears a newer retry's thread or lock.
                if held is not None:
                    held.release()
                    if self._task_locks.get(task_id) is held:
                        self._task_locks.pop(task_id, None)
                current = threading.current_thread()
                if self._threads.get(task_id) is current:
                    self._threads.pop(task_id, None)
                entry = self._task_cleanup.get(task_id)
                if entry is not None and entry[1] is finished:
                    self._task_cleanup.pop(task_id, None)
            finally:
                finished.set()

    def wait_task(self, task_id: str, timeout: float = 10.0) -> dict[str, Any]:
        """Wait for a background task (mainly tests / callers needing sync)."""

        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            task = self._find(task_id)
            if task.get("status") not in ACTIVE_STATUSES:
                remaining = max(0.0, deadline - time.monotonic())
                self._wait_task_cleanup(task_id, remaining)
                return self._public(task)
            time.sleep(0.02)
        return self._public(self._find(task_id))

    def approve(self, task_id: str, mode: str = "all", *, second_confirmed: bool = False) -> dict[str, Any]:
        task = self._find(task_id)
        if mode not in {"all", "necessary", "cancel"}:
            raise AgentModeError("审批选项只能是 all / necessary / cancel")
        if mode == "cancel":
            return self.cancel(task_id)
        if task.get("status") not in APPROVAL_STATUSES:
            raise AgentModeError("这个任务当前不需要审批")
        items = task.get("items") or []
        selected = [i for i in items if i["status"] == "pending" and (mode == "all" or i.get("required"))]
        second_items = [i for i in selected if i.get("requires_admin") or i.get("runs_third_party")]
        if second_items and not second_confirmed:
            task["status"] = "awaiting_second_confirm"
            task["approval"]["pending_mode"] = mode
            task["approval"]["second_required"] = [i["id"] for i in second_items]
            task["updated_at"] = _now()
            self._append_timeline(task, "approval", "有需要管理员权限或运行第三方代码的步骤，请再次确认", "warn")
            with self._lock:
                self._save()
            public = self._public(task)
            public["needs_second_confirmation"] = True
            public["second_items"] = [{"id": i["id"], "title": i["title"], "risk": i["risk"]} for i in second_items]
            return public
        for item in items:
            if item["status"] == "pending":
                if mode == "necessary" and not item.get("required"):
                    item["status"] = "skipped"
                    item["log"].append("用户选择只装必要项，已跳过")
                elif item in selected:
                    item["approved"] = True
        task["approval"] = {
            "state": "approved_all" if mode == "all" else "approved_necessary",
            "mode": mode,
            "second_confirmed": bool(second_confirmed),
        }
        task["status"] = "awaiting_approval"
        task["updated_at"] = _now()
        self._append_timeline(task, "approval", "已同意并继续" if mode == "all" else "只执行必要步骤")
        self._begin(task)
        return self._public(task)

    def pause(self, task_id: str) -> dict[str, Any]:
        task = self._find(task_id)
        if task.get("status") not in {"running", "awaiting_approval", "awaiting_second_confirm"}:
            raise AgentModeError("只有进行中或等待确认的任务可以暂停")
        task["pause_requested"] = True
        if task.get("status") in APPROVAL_STATUSES:
            task["status"] = "paused"
            task["updated_at"] = _now()
            self._append_timeline(task, "pause", "任务已暂停")
            self._save()
        else:
            self._append_timeline(task, "pause", "正在暂停：当前步骤完成后停下")
            self._save()
        return self._public(task)

    def resume(self, task_id: str) -> dict[str, Any]:
        task = self._find(task_id)
        status = task.get("status")
        if status == "paused" or (
            status in APPROVAL_STATUSES and task.get("approval", {}).get("state") in {"pending", "awaiting"}
        ):
            if (
                status == "paused"
                and task.get("approval", {}).get("state") == "pending"
                and not any(i.get("approved") for i in task.get("items") or [])
            ):
                task["status"] = "awaiting_approval"
                task["pause_requested"] = False
                task["updated_at"] = _now()
                self._append_timeline(task, "resume", "已恢复，等待你的同意")
                self._save()
                return self._public(task)
            task["pause_requested"] = False
            self._begin(task)
            return self._public(task)
        if status == "awaiting_second_confirm":
            raise AgentModeError("请先确认管理员/第三方执行项")
        raise AgentModeError("只有已暂停的任务可以继续")

    def cancel(self, task_id: str) -> dict[str, Any]:
        task = self._find(task_id)
        if task.get("status") in {"completed", "rolled_back"}:
            raise AgentModeError("已完成的任务不能再取消，可使用回滚")
        task["cancel_requested"] = True
        if task.get("status") in APPROVAL_STATUSES | {"paused", "planning", "awaiting_action_confirm"}:
            task["status"] = "cancelled"
            task["pending_confirmation"] = None
            task["updated_at"] = _now()
            for item in task.get("items") or []:
                if item["status"] == "pending":
                    item["status"] = "skipped"
            self._append_timeline(task, "cancel", "已取消任务", "warn")
            self._save()
        else:
            self._append_timeline(task, "cancel", "正在取消：正在终止当前引擎步骤")
            self._save()
        return self._public(task)

    def confirm_action(self, task_id: str, *, allow: bool = True) -> dict[str, Any]:
        """Answer a paused dangerous/privileged action confirmation."""

        task = self._find(task_id)
        if task.get("status") != "awaiting_action_confirm":
            raise AgentModeError("当前没有等待确认的操作")
        conf = dict(task.get("pending_confirmation") or {})
        signature = str(conf.get("signature") or "")
        item = next((i for i in task.get("items") or [] if i.get("id") == conf.get("item_id")), None)
        task["pending_confirmation"] = None
        if allow:
            approved = task.setdefault("approved_actions", [])
            if signature and signature not in approved:
                approved.append(signature)
            self._append_timeline(task, "approval", f"你已允许：{conf.get('title') or '继续执行'}", "ok")
            task["updated_at"] = _now()
            self._save()
            self._begin(task)
            return self._public(task)
        denied = task.setdefault("denied_actions", [])
        if signature and signature not in denied:
            denied.append(signature)
        self._append_timeline(task, "approval", f"你已拒绝：{conf.get('title') or '该操作'}", "warn")
        if (task.get("engine") or {}).get("kind") == "external":
            if item is not None:
                item["status"] = "failed"
                item["error"] = "用户拒绝执行需要确认的操作"
            task["status"] = "failed"
            task["error"] = "已按你的选择停止：拒绝执行需要确认的操作"
            task["updated_at"] = _now()
            self._write_result(task)
            self._save()
            return self._public(task)
        state = task.get("agent_state")
        if isinstance(state, dict):
            pending = state.get("pending_tool")
            if isinstance(pending, dict):
                state["pending_tool"] = None
                state.setdefault("messages", []).append(
                    {
                        "role": "user",
                        "content": "工具结果（run_script）：用户拒绝执行该脚本。请不要再次尝试同一脚本，改用不需要运行脚本的方式，或直接说明无法完成。",  # noqa: E501
                    }
                )
            task["agent_state"] = state
            task["updated_at"] = _now()
            self._save()
            self._begin(task)
            return self._public(task)
        task["status"] = "failed"
        task["error"] = "已按你的选择停止：拒绝执行需要确认的操作"
        task["updated_at"] = _now()
        self._write_result(task)
        self._save()
        return self._public(task)

    def retry(self, task_id: str) -> dict[str, Any]:
        task = self._find(task_id)
        if task.get("status") not in {"failed", "cancelled", "paused"}:
            raise AgentModeError("只有失败、取消或暂停的任务可以重试")
        if task.get("approval", {}).get("state") == "pending":
            # Cancelled while waiting for approval: return to the approval card.
            for item in task.get("items") or []:
                if item["status"] == "skipped" and not item.get("approved"):
                    item["status"] = "pending"
            task["status"] = "awaiting_approval"
            task["updated_at"] = _now()
            self._append_timeline(task, "retry", "重新打开审批清单")
            self._save()
            return self._public(task)
        task["cancel_requested"] = False
        task["pause_requested"] = False
        task["error"] = ""
        task["pending_confirmation"] = None
        task["repair_steps"] = []
        if task.get("status") == "paused" and isinstance(task.get("agent_state"), dict):
            # Paused local agent resumes from its saved conversation state.
            pass
        else:
            task["agent_state"] = None
        for item in task.get("items") or []:
            if item["status"] == "failed":
                item["status"] = "pending"
                item["error"] = ""
                item["log"] = []
                item.pop("repair_steps", None)
            elif item["status"] == "running" or item["status"] == "skipped" and item.get("approved"):
                item["status"] = "pending"
            elif item["status"] == "pending" and not item.get("approved"):
                item["approved"] = bool(task.get("approval", {}).get("state", "").startswith("approved"))
        self._append_timeline(task, "retry", "重新运行未完成的步骤")
        self._begin(task)
        return self._public(task)

    @staticmethod
    def continue_in_engine_info(task: dict[str, Any]) -> dict[str, Any]:
        engine = task.get("engine") or {}
        workspace = task.get("workspace") or ""
        brief = engine.get("brief_path") or ""
        command = engine.get("launch_command") or ""
        cli = str(engine.get("cli_path") or "")
        engine_id = str(engine.get("tool_id") or engine.get("id") or "")
        non_interactive = ""
        prompt = f"请阅读 {brief} 并在当前工作区继续完成任务"
        if engine_id == "claude_code" and cli:
            non_interactive = f'"{cli}" -p "{prompt}" --output-format stream-json --verbose --permission-mode manual'
        elif engine_id == "opencode" and cli:
            non_interactive = f'"{cli}" run --format json --dir "{workspace}" "{prompt}"'
        elif engine_id == "dsh" and cli:
            non_interactive = (
                f'"{cli}" headless --json --permission-mode workspace-write --approval-policy ask "{prompt}"'
            )
        elif engine_id == "codex" and cli:
            non_interactive = f'"{cli}" exec --json --cd "{workspace}" "{prompt}"'
        return {
            "engine": engine,
            "workspace": workspace,
            "brief_path": brief,
            "launch_command": command,
            "launch_script": engine.get("launch_script") or "",
            "continue_command": non_interactive or (f'{command} --read "{brief}"' if command and brief else ""),
            "interactive_command": command,
            "available": bool(engine.get("kind") == "external" and (engine.get("launch_command") or cli)),
        }

    # ------------------------------------------------------------- execution
    def _check_control(self, task: dict[str, Any]) -> None:
        if task.get("cancel_requested"):
            raise _AgentCancelled("任务已取消")
        if task.get("pause_requested"):
            raise _AgentPaused("任务已暂停")

    def _execute_task(self, task_id: str) -> None:
        task = self._find(task_id)
        started = time.monotonic()
        try:
            self._ensure_workspace(task)
            self._write_brief(task)
            for item in task.get("items") or []:
                self._check_control(task)
                if not item.get("approved") or item["status"] != "pending":
                    continue
                item["status"] = "running"
                item["started_at"] = _now()
                item["started_monotonic"] = time.monotonic()
                task["updated_at"] = _now()
                self._append_timeline(task, "step", f"开始：{item['title']}", "running", step_id=item["id"])
                with self._lock:
                    self._save()
                try:
                    result_text, rollback = self._execute_action(task, item)
                    item["status"] = "done"
                    item["result"] = str(result_text or "")
                    item["rollback"] = rollback
                    item["duration_ms"] = round(
                        (time.monotonic() - float(item.pop("started_monotonic", time.monotonic()))) * 1000, 1
                    )
                    item.pop("started_monotonic", None)
                    item["log"].append("完成")
                    self._append_timeline(
                        task,
                        "step",
                        f"完成：{item['title']}",
                        "ok",
                        step_id=item["id"],
                        duration_ms=item["duration_ms"],
                    )
                    if (
                        item["result"]
                        and Path(str(item["result"])).is_absolute()
                        and Path(str(item["result"])).exists()
                    ) and str(item["result"]) not in task.setdefault("artifacts", []):
                        task["artifacts"].append(str(item["result"]))
                except _AgentConfirmRequired as exc:
                    item["status"] = "pending"
                    item["approved"] = True
                    item.pop("started_monotonic", None)
                    conf = dict(exc.confirmation)
                    conf["item_id"] = item["id"]
                    task["pending_confirmation"] = conf
                    if exc.state is not None:
                        task["agent_state"] = exc.state
                    task["status"] = "awaiting_action_confirm"
                    task["updated_at"] = _now()
                    self._append_timeline(
                        task,
                        "approval",
                        f"需要你确认：{conf.get('title') or '危险/需要授权的操作'}",
                        "warn",
                        step_id=item["id"],
                        command=conf.get("command"),
                        path=conf.get("path"),
                    )
                    self._save()
                    return
                except _AgentPaused:
                    item["status"] = "pending"
                    item["approved"] = True
                    item.pop("started_monotonic", None)
                    task["status"] = "paused"
                    task["pause_requested"] = False
                    task["updated_at"] = _now()
                    self._append_timeline(task, "pause", "任务已暂停，可稍后继续", "warn")
                    self._save()
                    return
                except _AgentCancelled:
                    item["status"] = "skipped"
                    item.pop("started_monotonic", None)
                    task["status"] = "cancelled"
                    task["cancel_requested"] = False
                    task["updated_at"] = _now()
                    self._append_timeline(task, "cancel", "任务已取消", "warn")
                    self._save()
                    return
                except Exception as exc:  # noqa: BLE001 - surface item failure
                    item["status"] = "failed"
                    item["error"] = str(exc)
                    item["log"].append(f"失败：{exc}")
                    if getattr(exc, "rollback", None):
                        item["rollback"] = exc.rollback
                    if getattr(exc, "repair_steps", None):
                        item["repair_steps"] = list(exc.repair_steps)
                        task["repair_steps"] = list(exc.repair_steps)
                    item.pop("started_monotonic", None)
                    task["status"] = "failed"
                    task["error"] = f"{item['title']} 失败：{exc}"
                    task["updated_at"] = _now()
                    self._append_timeline(task, "step", f"失败：{item['title']} — {exc}", "error", step_id=item["id"])
                    self._write_result(task)
                    self._save()
                    return
                with self._lock:
                    self._save()
            task["status"] = "completed"
            task["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
            task["updated_at"] = _now()
            summary = self._finalize(task)
            task["result"] = summary
            self._append_timeline(task, "done", "任务完成：" + str(summary.get("summary") or ""), "ok")
            self._write_result(task)
            with self._lock:
                self._save()
        except _AgentCancelled:
            task["status"] = "cancelled"
            task["cancel_requested"] = False
            task["updated_at"] = _now()
            self._append_timeline(task, "cancel", "任务已取消", "warn")
            self._save()
        except _AgentPaused:
            task["status"] = "paused"
            task["pause_requested"] = False
            task["updated_at"] = _now()
            self._append_timeline(task, "pause", "任务已暂停，可稍后继续", "warn")
            self._save()
        except Exception as exc:  # noqa: BLE001 - fail the task cleanly
            task["status"] = "failed"
            task["error"] = str(exc)
            task["updated_at"] = _now()
            self._append_timeline(task, "error", f"任务失败：{exc}", "error")
            self._write_result(task)
            self._save()

    def _ensure_workspace(self, task: dict[str, Any]) -> Path:
        workspace = Path(task["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        task["workspace"] = str(workspace)
        if isinstance(task.get("engine"), dict):
            task["engine"]["workspace"] = str(workspace)
            task["engine"]["brief_path"] = str(workspace / "brief.md")
        return workspace

    def _write_brief(self, task: dict[str, Any]) -> Path:
        workspace = Path(task["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        understanding = task.get("understanding") or {}
        lines = [
            "# 任务简报",
            "",
            f"- 任务编号：{task['id']}",
            f"- 用户原始需求：{task.get('requirement', '')}",
            f"- 目标：{understanding.get('goal', '')}",
            f"- 说明：{understanding.get('summary', '')}",
            f"- 执行引擎：{(task.get('engine') or {}).get('name', '')}",
            f"- 工作区：{workspace}",
            "",
            "## 计划步骤",
        ]
        for idx, item in enumerate(task.get("items") or [], start=1):
            lines.append(
                f"{idx}. [{item.get('kind')}] {item.get('title')} — {item.get('purpose')}（状态：{item.get('status')}）"
            )
        lines.extend(
            [
                "",
                "## 安全边界",
                "- 只写入任务工作区或应用数据目录；修改配置前已备份，可回滚。",
                "- 第三方技能/MCP 内容按不可信数据处理，不执行未审计脚本。",
                "- 没有用户确认不执行任何下载、安装、配置或第三方命令。",
            ]
        )
        path = workspace / "brief.md"
        atomic_write_text(path, "\n".join(lines) + "\n")
        if path.exists() and str(path) not in (task.get("artifacts") or []):
            task.setdefault("artifacts", []).append(str(path))
        return path

    def _write_result(self, task: dict[str, Any]) -> None:
        workspace = Path(task["workspace"])
        engine = task.get("engine") or {}
        lines = [
            f"# 任务结果：{task['id']}",
            "",
            f"- 状态：{task.get('status')}",
            f"- 需求：{task.get('requirement', '')}",
            f"- 执行引擎：{engine.get('name', '')}" + (f"（{engine.get('version')}）" if engine.get("version") else ""),
            f"- 工作区：{workspace}",
        ]
        if task.get("error"):
            lines.append(f"- 错误：{task['error']}")
        if task.get("repair_steps"):
            lines.extend(["", "## 准备/修复建议"])
            for step in task["repair_steps"]:
                lines.append(f"- {step}")
        lines.extend(["", "## 步骤结果"])
        for item in task.get("items") or []:
            lines.append(
                f"- {item['title']} [{item['status']}] {item.get('result') or item.get('error') or ''}".rstrip()
            )
            for step in item.get("repair_steps") or []:
                lines.append(f"  - {step}")
            for cmd in item.get("commands") or []:
                if isinstance(cmd, dict):
                    lines.append(f"  - 命令：`{cmd.get('command', '')}`（退出码：{cmd.get('exit_code', '未记录')}）")
        if task.get("result"):
            lines.extend(["", "## 摘要", str(task["result"].get("summary") or "")])
            artifacts = task["result"].get("artifacts") or task.get("artifacts") or []
            if artifacts:
                lines.extend(["", "## 产物清单"])
                for path in artifacts:
                    lines.append(f"- {path}")
        elif task.get("artifacts"):
            lines.extend(["", "## 产物清单"])
            for path in task["artifacts"]:
                lines.append(f"- {path}")
        timeline = task.get("timeline") or []
        if timeline:
            lines.extend(["", "## 最近时间线"])
            for entry in timeline[-20:]:
                lines.append(f"- [{entry.get('kind')}] {entry.get('message')}")
        path = workspace / "result.md"
        with contextlib.suppress(OSError):
            atomic_write_text(path, "\n".join(lines) + "\n")
            if str(path) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(path))

    def _finalize(self, task: dict[str, Any]) -> dict[str, Any]:
        done = [i for i in task.get("items") or [] if i["status"] == "done"]
        skipped = [i for i in task.get("items") or [] if i["status"] == "skipped"]
        engine = task.get("engine") or {}
        commands = [c for i in task.get("items") or [] for c in (i.get("commands") or []) if isinstance(c, dict)]
        engine_note = ""
        if engine.get("kind") == "external":
            result_text = str(task.get("engine_result_text") or "").strip()
            engine_note = (
                f"已由 {engine.get('name')} 在工作区实际执行"
                + (f"，执行了 {len(commands)} 条命令" if commands else "")
                + "。"
                + (f"引擎总结：{result_text[:300]} " if result_text else "")
                + "可点击「在外部引擎中继续」、重新运行或回滚。"
            )
        elif (task.get("understanding") or {}).get("category") == "image":
            engine_note = "已调用本机画图模型生成图片并放入任务工作区。"
        elif engine.get("kind") == "builtin":
            engine_note = "已由内置本地 AI 助手在工作区完成任务。"
        summary = f"完成了 {len(done)} 个步骤" + (f"，跳过 {len(skipped)} 个可选步骤" if skipped else "") + "。"
        result_path = str(Path(task["workspace"]) / "result.md")
        artifacts = [a for a in task.get("artifacts") or [] if a != result_path]
        artifacts.append(result_path)
        if task.get("agent_final_answer"):
            summary = str(task["agent_final_answer"])[:400]
        else:
            llm_summary = self._final_summary(task)
            if llm_summary:
                summary = llm_summary
        return {
            "summary": summary + (" " + engine_note if engine_note else ""),
            "artifacts": list(dict.fromkeys(artifacts)),
            "workspace": task["workspace"],
            "engine": engine.get("id"),
            "commands": commands,
            "next_actions": ["continue_in_engine", "rerun", "rollback"]
            if engine.get("kind") == "external"
            else ["rerun", "rollback"],
        }

    def _final_summary(self, task: dict[str, Any]) -> str:
        if os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}:
            return ""
        snapshot_chat = []
        with contextlib.suppress(Exception):
            snapshot_chat = [
                m for m in self.c.workbench.list_models() if m.get("workbench_type") == "chat" and m.get("supported")
            ]
        if not snapshot_chat:
            return ""
        model = next((m for m in snapshot_chat if m.get("status") == "running"), snapshot_chat[0])
        try:
            if model.get("runtime") in OPENAI_COMPATIBLE_RUNTIMES:
                reply = openai_chat(
                    str(model.get("endpoint") or "").rstrip("/"),
                    str(model.get("runtime_model") or ""),
                    [
                        {
                            "role": "user",
                            "content": f"用一两句中文总结已完成任务，不要编造：需求={task.get('requirement')}；步骤="
                            + "、".join(i["title"] for i in task.get("items") or [] if i["status"] == "done"),
                        }
                    ],
                    temperature=0.1,
                    max_tokens=180,
                    timeout=6.0,
                )
                return str(reply.get("content") or "").strip()
        except Exception:  # noqa: BLE001
            return ""
        return ""

    def _execute_action(self, task: dict[str, Any], item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        action = item.get("action") or {}
        kind = action.get("type")
        if kind == "deploy_model":
            return self._do_deploy_model(task, item, action)
        if kind == "install_tool":
            return self._do_install_tool(task, item, action)
        if kind == "install_skill":
            return self._do_install_skill(task, item, action)
        if kind == "register_mcp":
            return self._do_register_mcp(task, item, action)
        if kind == "apply_coding_tool":
            return self._do_apply_coding_tool(task, item, action)
        if kind == "handoff_engine":
            return self._do_handoff_engine(task, item, action)
        if kind == "run_engine":
            return self._do_run_engine(task, item, action)
        if kind == "run_model_task":
            return self._do_run_model_task(task, item, action)
        if kind == "run_local_agent":
            return self._do_local_agent(task, item, action)
        if kind == "builtin_run":
            self._write_brief(task)
            self._append_timeline(task, "engine_result", "已汇总安装/登记结果并写入结果摘要", "ok")
            return str(Path(task["workspace"]) / "brief.md"), None
        raise AgentModeError(f"不支持的步骤类型：{kind}")

    # --------------------------------------------------- workspace snapshots
    @staticmethod
    def _walk_workspace_files(workspace: Path) -> list[Path]:
        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
        out: list[Path] = []
        try:
            for root, dirs, files in os.walk(workspace):
                dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
                for name in sorted(files):
                    out.append(Path(root) / name)
        except OSError:
            pass
        return out

    def _snapshot_workspace(self, task: dict[str, Any]) -> dict[str, Any]:
        workspace = Path(task["workspace"])
        workspace.mkdir(parents=True, exist_ok=True)
        files: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        partial = False
        backup_root = self.backups_dir / task["id"] / "workspace_files"
        for path in self._walk_workspace_files(workspace):
            rel = path.relative_to(workspace).as_posix()
            if rel in INTERNAL_WORKSPACE_FILES or path.name == "result.md" or path.name == ".agent_meta.json":
                continue
            if len(files) >= WORKSPACE_SNAPSHOT_MAX_FILES:
                partial = True
                break
            try:
                stat = path.stat()
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            backup: str | None = None
            if total_bytes + int(stat.st_size) <= WORKSPACE_SNAPSHOT_MAX_BYTES and stat.st_size <= 5 * 1024 * 1024:
                try:
                    backup_root.mkdir(parents=True, exist_ok=True)
                    dest = backup_root / (hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12] + "-" + path.name)
                    shutil.copy2(path, dest)
                    backup = str(dest)
                    total_bytes += int(stat.st_size)
                except OSError:
                    backup = None
            else:
                partial = True
            files[rel] = {"sha256": digest, "backup": backup, "size": int(stat.st_size)}
        return {"files": files, "partial": partial, "total_bytes": total_bytes}

    def _collect_workspace_artifacts(self, task: dict[str, Any]) -> list[str]:
        workspace = Path(task["workspace"])
        snapshot = (task.get("workspace_snapshot") or {}).get("files") or {}
        artifacts = task.setdefault("artifacts", [])
        added: list[str] = []
        for path in self._walk_workspace_files(workspace):
            rel = path.relative_to(workspace).as_posix()
            if rel in INTERNAL_WORKSPACE_FILES:
                continue
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            old = snapshot.get(rel)
            if old is None or str(old.get("sha256") or "") != digest:
                full = str(path)
                if full not in artifacts:
                    artifacts.append(full)
                    added.append(full)
        return added

    def _rollback_workspace_restore(self, rb: dict[str, Any]) -> None:
        workspace = Path(str(rb.get("workspace") or ""))
        if not workspace.is_dir():
            return
        snapshot = rb.get("snapshot") if isinstance(rb.get("snapshot"), dict) else {}
        files = snapshot.get("files") if isinstance(snapshot.get("files"), dict) else {}
        skipped: list[str] = []
        for path in list(self._walk_workspace_files(workspace)):
            rel = path.relative_to(workspace).as_posix()
            if rel in INTERNAL_WORKSPACE_FILES:
                continue
            if rel not in files:
                if self._within(path, [workspace]):
                    with contextlib.suppress(OSError):
                        path.unlink()
                continue
            old = files.get(rel) if isinstance(files.get(rel), dict) else {}
            try:
                current = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                current = ""
            if current == old.get("sha256"):
                continue
            backup = old.get("backup")
            if backup and Path(str(backup)).is_file():
                shutil.copy2(Path(str(backup)), path)
            else:
                skipped.append(rel)
        if skipped:
            raise AgentModeError("部分工作区文件因快照上限未能恢复：" + "、".join(skipped[:5]))

    # ------------------------------------------------------ real engine runner
    def _spawn_engine_process(self, command: list[str], cwd: str, env: dict[str, str] | None = None) -> Any:
        return subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            **hidden_subprocess_kwargs(),
        )

    @staticmethod
    def _terminate_process(proc: Any) -> None:
        with contextlib.suppress(Exception):
            if proc.poll() is None:
                proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                proc.wait(timeout=2.0)

    @staticmethod
    def _engine_prompt(task: dict[str, Any]) -> str:
        workspace = str(task.get("workspace") or "")
        brief = str((task.get("engine") or {}).get("brief_path") or "")
        return make_agent_prompt(str(task.get("requirement") or ""), workspace, brief)

    def _record_engine_event(self, task: dict[str, Any], item: dict[str, Any], evt: dict[str, Any]) -> None:
        etype = str(evt.get("type") or "status")
        text = str(evt.get("text") or "")
        data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
        if not text:
            return
        events = task.setdefault("engine_events", [])
        events.append({"at": _now(), "type": etype, "text": text[:2000], "data": data})
        if len(events) > MAX_ENGINE_EVENTS:
            del events[:-MAX_ENGINE_EVENTS]
        item_log = item.setdefault("log", [])
        item_log.append(text[:500])
        if len(item_log) > 80:
            del item_log[:-80]
        status = {"error": "error", "blocked": "error", "approval": "warn", "result": "ok"}.get(etype, "running")
        kind = {
            "file_read": "file_read",
            "file_write": "file_write",
            "search": "search",
            "command": "command",
            "command_done": "command_done",
            "approval": "approval",
            "blocked": "blocked",
            "output": "engine_output",
            "result": "engine_result",
            "error": "error",
            "status": "engine_status",
            "tool_result": "tool_result",
        }.get(etype, etype)
        extra: dict[str, Any] = {
            "command": data.get("command"),
            "path": data.get("path"),
            "exit_code": data.get("exit_code"),
            "tool": data.get("tool"),
        }
        self._append_timeline(task, kind, text, status, **extra)
        if etype == "command":
            command = str(data.get("command") or "")
            if command:
                item.setdefault("commands", []).append(
                    {"command": command, "started_at": _now(), "exit_code": data.get("exit_code")}
                )
        elif etype == "command_done":
            command = str(data.get("command") or "")
            for record in reversed(item.get("commands") or []):
                if isinstance(record, dict) and (not command or record.get("command") == command):
                    if data.get("exit_code") is not None:
                        record["exit_code"] = data.get("exit_code")
                    if data.get("output"):
                        record["output_preview"] = str(data.get("output"))[:400]
                    break
        elif etype == "file_write" and data.get("path"):
            path = Path(str(data["path"]))
            if path.is_absolute() and path.is_file() and str(path) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(path))
        elif etype == "result":
            task["engine_result_text"] = text
        elif etype == "error":
            task["engine_last_error"] = text

    def _write_continue_file(self, task: dict[str, Any]) -> Path | None:
        engine = task.get("engine") or {}
        if engine.get("kind") != "external":
            return None
        workspace = self._ensure_workspace(task)
        brief = self._write_brief(task)
        name = engine.get("name") or engine.get("id")
        info = self.continue_in_engine_info(task)
        lines = [
            f"# 在 {name} 中继续",
            "",
            f"- 任务工作区：`{workspace}`",
            f"- 任务简报：`{brief}`",
            f"- 本次自动执行命令预览：`{(engine.get('capability') or {}).get('command_preview') or engine.get('command_preview') or ''}`",  # noqa: E501
            "",
            "## 继续执行（非交互）",
            f"`{info.get('continue_command') or ''}`",
            "",
            "## 手动交互继续",
            f"`{info.get('interactive_command') or engine.get('launch_command') or ''}`",
            "",
            "安全提示：第三方工具会读取工作区并可能运行命令；只在确认简报内容后启动，危险操作会被拦截或要求确认。",
        ]
        path = workspace / "continue_in_engine.md"
        atomic_write_text(path, "\n".join(lines) + "\n")
        return path

    def _do_run_engine(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        engine = task.get("engine") or {}
        engine_id = str(engine.get("tool_id") or action.get("tool_id") or engine.get("id") or "")
        cli = str(engine.get("cli_path") or "")
        if engine.get("kind") != "external" or not engine_id:
            raise AgentModeError("没有可用的外部执行引擎，请重新规划或检查引擎状态。")
        if not cli or not Path(cli).is_file():
            raise AgentModeError(
                f"找不到 {engine.get('name') or engine_id} 的可执行文件。",
                repair_steps=[
                    f"在终端运行 {engine_id.replace('_', '-')} --version 确认已安装",
                    "重新打开「交给 AI」页面刷新引擎探测结果",
                    "或在「本地模型」工作台部署并启动一个文本模型，改用内置本地 AI 助手",
                ],
            )
        workspace = self._ensure_workspace(task)
        self._write_brief(task)
        task["workspace_snapshot"] = task.get("workspace_snapshot") or self._snapshot_workspace(task)
        rollback = {
            "type": "workspace_restore",
            "workspace": str(workspace),
            "snapshot": task.get("workspace_snapshot") or {},
        }
        try:
            command = self.engine_registry.build_command(
                engine_id,
                cli,
                str(workspace),
                self._engine_prompt(task),
                capability=engine.get("capability") if isinstance(engine.get("capability"), dict) else None,
                tool=engine,
            )
        except Exception as exc:  # noqa: BLE001
            raise AgentModeError(
                f"无法构建 {engine.get('name')} 的执行命令：{exc}",
                repair_steps=["重新探测引擎（刷新页面），或查看该工具的 --help 确认非交互参数"],
                rollback=rollback,
            ) from exc
        item["command_preview"] = str(
            (engine.get("capability") or {}).get("command_preview") or (engine.get("command_preview") or "")
        )
        self._append_timeline(
            task,
            "engine_status",
            f"启动 {engine.get('name')}：{item['command_preview'] or '非交互模式'}",
            "running",
            engine=engine_id,
        )
        self._save()
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        try:
            proc = self._spawn_engine_process(command, str(workspace), env)
        except FileNotFoundError as exc:
            raise AgentModeError(
                f"无法启动 {engine.get('name')}：找不到可执行文件 {cli}",
                repair_steps=["确认该工具已加入 PATH 或重新安装后刷新探测"],
                rollback=rollback,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            raise AgentModeError(f"无法启动 {engine.get('name')}：{exc}", rollback=rollback) from exc

        line_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()

        def _reader(stream: Any, label: str) -> None:
            try:
                for line in iter(stream.readline, ""):
                    line_queue.put((label, line))
            except Exception:  # noqa: BLE001 - stream closed
                pass
            finally:
                with contextlib.suppress(Exception):
                    stream.close()
                line_queue.put((label, None))

        readers = [
            threading.Thread(target=_reader, args=(proc.stdout, "stdout"), daemon=True),
            threading.Thread(target=_reader, args=(proc.stderr, "stderr"), daemon=True),
        ]
        for thread in readers:
            thread.start()
        deadline = time.monotonic() + float(self.engine_timeout_seconds)
        output_bytes = 0
        eof_streams = 0
        last_result = ""
        approved = set(str(x) for x in (task.get("approved_actions") or []))
        try:
            while True:
                self._check_control(task)
                now = time.monotonic()
                if now > deadline:
                    self._terminate_process(proc)
                    raise AgentModeError(
                        f"{engine.get('name')} 执行超时（超过 {int(self.engine_timeout_seconds)} 秒），已终止",
                        rollback=rollback,
                    )
                try:
                    label, line = line_queue.get(timeout=0.1)
                except queue.Empty:
                    if proc.poll() is not None and not any(t.is_alive() for t in readers):
                        break
                    continue
                if line is None:
                    eof_streams += 1
                    if eof_streams >= 2 and proc.poll() is not None:
                        break
                    continue
                output_bytes += len(line.encode("utf-8", "replace"))
                if output_bytes > int(self.engine_output_limit_bytes):
                    self._terminate_process(proc)
                    raise AgentModeError(
                        f"{engine.get('name')} 输出超过上限（{int(self.engine_output_limit_bytes // 1024)} KB），已终止",  # noqa: E501
                        rollback=rollback,
                    )
                events = self.engine_registry.parse_line(
                    engine_id, line, workspace=str(workspace), approved_actions=approved
                )
                for evt in events:
                    etype = str(evt.get("type") or "")
                    data = evt.get("data") if isinstance(evt.get("data"), dict) else {}
                    if etype == "blocked":
                        self._terminate_process(proc)
                        raise AgentModeError(
                            f"安全拦截：{evt.get('text') or '引擎试图执行被禁止的操作'}",
                            repair_steps=[
                                "检查任务描述是否要求访问工作区外文件或危险命令",
                                "修改需求后重新运行，或改用只操作任务工作区的写法",
                            ],
                            rollback=rollback,
                        )
                    if etype == "approval":
                        self._terminate_process(proc)
                        conf = {
                            "title": str(evt.get("text") or "需要你确认后继续"),
                            "detail": str(evt.get("text") or ""),
                            "command": data.get("command"),
                            "path": data.get("path"),
                            "tool": data.get("tool"),
                            "signature": data.get("signature") or "",
                            "confirmation_kind": data.get("confirmation_kind") or "engine",
                        }
                        item["log"].append(f"等待确认：{conf['title']}")
                        raise _AgentConfirmRequired(conf)
                    self._record_engine_event(task, item, evt)
                    if etype == "result":
                        last_result = str(evt.get("text") or "")
                    self._save()
            try:
                exit_code = int(proc.wait(timeout=5.0))
            except Exception:  # noqa: BLE001
                self._terminate_process(proc)
                exit_code = int(proc.poll() if proc.poll() is not None else -1)
        except (_AgentPaused, _AgentCancelled, _AgentConfirmRequired):
            if proc.poll() is None:
                self._terminate_process(proc)
            raise
        except AgentModeError:
            if proc.poll() is None:
                self._terminate_process(proc)
            raise
        if exit_code != 0:
            last_error = str(task.get("engine_last_error") or "")
            tail = last_error or last_result or "未返回错误详情"
            raise AgentModeError(
                f"{engine.get('name')} 执行失败（退出码 {exit_code}）：{truncate_for_error(tail)}",
                repair_steps=[
                    f"在任务工作区打开 brief.md，并用终端运行 `{item.get('command_preview') or engine.get('command_preview') or engine_id}` 查看完整错误",  # noqa: E501
                    "确认该引擎已登录/配置可用（本机登录状态："
                    + str(engine.get("auth_detail") or engine.get("auth") or "未知")
                    + "）",
                    "修改需求或环境后点击「重试」；也可改用内置本地 AI 助手或另一个已安装引擎",
                ],
                rollback=rollback,
            )
        self._collect_workspace_artifacts(task)
        self._write_continue_file(task)
        item["exit_code"] = exit_code
        result_text = last_result.strip() or f"{engine.get('name')} 已在工作区完成执行"
        task["engine_result_text"] = result_text
        self._append_timeline(task, "engine_result", f"{engine.get('name')} 执行结束（退出码 0）", "ok")
        return result_text, rollback

    # ------------------------------------------------------ image model path
    def _supported_image_model(self) -> dict[str, Any] | None:
        try:
            models = self.c.workbench.list_models()
        except Exception:  # noqa: BLE001
            return None
        supported = [m for m in models if m.get("workbench_type") == "image" and m.get("supported")]
        if not supported:
            return None
        running = [m for m in supported if m.get("status") == "running"]
        return (running or supported)[0]

    def _generate_image_via_workbench(self, task: dict[str, Any], item: dict[str, Any], prompt: str) -> list[str]:
        model = self._supported_image_model()
        if not model:
            raise AgentModeError(
                "没有可用的画图模型。请先在「模型广场」或工作台部署并启动 Qwen-Image 2.1 等画图模型，再重试。",
                repair_steps=[
                    "打开简单模式「画图」页，确认画图模型状态为可用，或按提示补齐模型组件",
                    "如果模型还没下载，在上方同意清单中允许下载，部署完成后点击「重试」",
                ],
            )
        uid = str(model.get("uid") or model.get("model_uid") or model.get("id") or model.get("name") or "")
        runner = getattr(self.c.workbench, "run", None)
        if not callable(runner):
            raise AgentModeError("当前工作台不支持直接生成图片（缺少 run 接口）。")
        cancel_event = threading.Event()
        box: dict[str, Any] = {}

        def _worker() -> None:
            try:
                box["result"] = runner(uid, {"type": "image", "prompt": prompt}, cancel_event=cancel_event)
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc

        thread = threading.Thread(target=_worker, daemon=True, name=f"agent-image-{task['id']}")
        thread.start()
        deadline = time.monotonic() + float(self.engine_timeout_seconds)
        while thread.is_alive():
            self._check_control(task)
            if time.monotonic() > deadline:
                cancel_event.set()
                thread.join(timeout=2.0)
                raise AgentModeError("画图模型执行超时，已取消本次生成")
            thread.join(0.1)
        if "error" in box:
            exc = box["error"]
            raise AgentModeError(
                f"画图失败：{exc}",
                repair_steps=[
                    "确认本机 ComfyUI 正在运行（可在「画图」页查看状态）",
                    "确认画图模型所需组件齐全且显卡有可用显存",
                    "修复后点击「重试」",
                ],
            )
        result = box.get("result") if isinstance(box.get("result"), dict) else {}
        images = result.get("images") if isinstance(result.get("images"), list) else []
        workspace = Path(task["workspace"])
        out_dir = workspace / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        output_root: Path | None = None
        getter = getattr(self.c.workbench, "_outputs_dir", None)
        if callable(getter):
            with contextlib.suppress(Exception):
                output_root = Path(getter())
        copied: list[str] = []
        for img in images:
            if not isinstance(img, dict):
                continue
            filename = Path(str(img.get("filename") or "")).name
            if not filename:
                continue
            dest = out_dir / filename
            if not self._within(dest, [workspace]):
                continue
            if output_root is not None and (output_root / filename).is_file():
                shutil.copy2(output_root / filename, dest)
            elif Path(filename).is_file():
                shutil.copy2(Path(filename), dest)
            else:
                continue
            copied.append(str(dest))
            if str(dest) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(dest))
            self._append_timeline(task, "file_write", f"已生成图片：{filename}", "ok", path=str(dest))
        if not copied:
            raise AgentModeError(
                "画图模型返回了结果，但没有找到生成图片文件。",
                repair_steps=["在「画图」页确认 ComfyUI 输出目录可读且磁盘空间充足", "修复后点击「重试」"],
            )
        return copied

    def _do_run_model_task(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        model_kind = str(action.get("model_kind") or (task.get("understanding") or {}).get("category") or "text")
        workspace = self._ensure_workspace(task)
        if model_kind != "image":
            label = {"video": "视频", "3d": "3D", "audio": "语音"}.get(model_kind, model_kind)
            raise AgentModeError(
                f"当前简单模式不会直接生成{label}，也没有把未生成标成成功。",
                repair_steps=[
                    f"已检查并准备本机{label}相关模型/工具（可在对应页面继续使用）",
                    "如需自动执行脚本或生成网页/工具，请安装并登录 Claude Code 或部署本地文本模型后重试",
                ],
            )
        task["workspace_snapshot"] = task.get("workspace_snapshot") or self._snapshot_workspace(task)
        rollback = {
            "type": "workspace_restore",
            "workspace": str(workspace),
            "snapshot": task.get("workspace_snapshot") or {},
        }
        self._append_timeline(task, "engine_status", "正在调用本机画图模型…", "running")
        self._save()
        try:
            copied = self._generate_image_via_workbench(task, item, str(task.get("requirement") or ""))
        except AgentModeError as exc:
            if exc.rollback is None:
                exc.rollback = rollback
            raise
        except _AgentPaused:
            raise
        except _AgentCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AgentModeError(f"画图失败：{exc}", rollback=rollback) from exc
        self._collect_workspace_artifacts(task)
        item["result"] = copied[0] if copied else ""
        return (copied[0] if copied else "已生成图片"), rollback

    # ------------------------------------------------- local built-in agent
    @staticmethod
    def _parse_agent_tool_call(text: str) -> tuple[str, dict[str, Any]] | None:
        if not text:
            return None
        stripped = text.strip()
        candidates: list[str] = []
        fenced = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        fenced = re.sub(r"\s*```$", "", fenced).strip()
        candidates.append(fenced)
        match = re.search(r"\{.*\}", fenced, re.S)
        if match and match.group(0) not in candidates:
            candidates.append(match.group(0))
        for cand in candidates:
            try:
                obj = json.loads(cand)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
                args = obj.get("arguments", obj.get("args", {}))
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                return str(obj["tool"]), args if isinstance(args, dict) else {}
        return None

    def _local_llm_chat(self, model: dict[str, Any], messages: list[dict[str, Any]], timeout: float) -> str:
        endpoint = str(model.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
        runtime_model = str(model.get("runtime_model") or model.get("model_id") or "")
        if model.get("runtime") in OPENAI_COMPATIBLE_RUNTIMES:
            reply = openai_chat(
                endpoint,
                runtime_model,
                messages,  # type: ignore[arg-type]
                temperature=0.1,
                max_tokens=1024,
                timeout=timeout,
            )
            return str(reply.get("content") or "").strip()
        body = {
            "model": runtime_model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 1024},
        }
        response = http_json(endpoint + "/api/chat", method="POST", json_body=body, timeout=timeout)
        return str((response.get("message") or {}).get("content") or response.get("response") or "").strip()

    def _safe_local_path(self, workspace: Path, raw: Any) -> Path:
        text = str(raw or "").strip()
        if not text:
            raise AgentModeError("缺少文件路径")
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = workspace / candidate
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise AgentModeError(f"文件路径无效：{text}") from exc
        if not self._within(resolved, [workspace]):
            raise AgentModeError(f"路径越界，已拒绝：{text}")
        return resolved

    def _list_workspace_text(self, workspace: Path) -> str:
        lines: list[str] = []
        for path in self._walk_workspace_files(workspace)[:60]:
            rel = path.relative_to(workspace).as_posix()
            if rel in INTERNAL_WORKSPACE_FILES:
                continue
            with contextlib.suppress(OSError):
                lines.append(f"- {rel} ({path.stat().st_size} bytes)")
        return "\n".join(lines) if lines else "（工作区目前为空）"

    def _backup_workspace_file(self, task: dict[str, Any], workspace: Path, path: Path) -> None:
        if not path.is_file():
            return
        rel = path.relative_to(workspace).as_posix()
        backup_root = self.backups_dir / task["id"] / "workspace_files"
        backup_root.mkdir(parents=True, exist_ok=True)
        dest = backup_root / (hashlib.sha1(rel.encode("utf-8")).hexdigest()[:12] + "-" + path.name)
        if not dest.exists():
            with contextlib.suppress(OSError):
                shutil.copy2(path, dest)

    def _execute_local_tool(
        self,
        task: dict[str, Any],
        item: dict[str, Any],
        workspace: Path,
        tool_name: str,
        args: dict[str, Any],
        model: dict[str, Any],
    ) -> dict[str, Any]:
        tool = str(tool_name or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if tool == "list_files":
            base = self._safe_local_path(workspace, args.get("path") or ".")
            if not base.is_dir():
                return {"ok": False, "error": "目录不存在"}
            files = []
            for path in self._walk_workspace_files(base)[:200]:
                rel = path.relative_to(workspace).as_posix()
                if rel in INTERNAL_WORKSPACE_FILES:
                    continue
                with contextlib.suppress(OSError):
                    files.append({"path": rel, "size": path.stat().st_size})
            self._append_timeline(task, "search", f"列出工作区文件（{len(files)} 个）", "ok")
            return {"ok": True, "files": files}
        if tool == "read_file":
            path = self._safe_local_path(workspace, args.get("path"))
            if not path.is_file():
                return {"ok": False, "error": f"文件不存在：{args.get('path')}"}
            if path.stat().st_size > LOCAL_AGENT_MAX_READ_BYTES:
                return {"ok": False, "error": "文件过大（上限 512 KB）"}
            text = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(workspace).as_posix()
            self._append_timeline(task, "file_read", f"读取文件：{rel}", "ok", path=str(path))
            return {"ok": True, "path": rel, "content": text[:12000], "truncated": len(text) > 12000}
        if tool == "write_file":
            path = self._safe_local_path(workspace, args.get("path"))
            if path == workspace.resolve():
                return {"ok": False, "error": "不能把工作区根目录当文件写入"}
            content = str(args.get("content") if args.get("content") is not None else "")
            if len(content.encode("utf-8", "replace")) > LOCAL_AGENT_MAX_WRITE_BYTES:
                return {"ok": False, "error": "写入内容过大（上限 512 KB）"}
            existed = path.is_file()
            if existed:
                self._backup_workspace_file(task, workspace, path)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, content)
            rel = path.relative_to(workspace).as_posix()
            if str(path) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(path))
            self._append_timeline(
                task, "file_write", f"{'修改' if existed else '创建'}文件：{rel}", "ok", path=str(path)
            )
            return {"ok": True, "path": rel, "bytes": len(content.encode("utf-8", "replace"))}
        if tool == "replace_in_file":
            path = self._safe_local_path(workspace, args.get("path"))
            if not path.is_file():
                return {"ok": False, "error": f"文件不存在：{args.get('path')}"}
            old = str(args.get("old") if args.get("old") is not None else "")
            new = str(args.get("new") if args.get("new") is not None else "")
            if not old:
                return {"ok": False, "error": "old 不能为空"}
            text = path.read_text(encoding="utf-8", errors="replace")
            if old not in text:
                return {"ok": False, "error": "没有找到要替换的原文"}
            self._backup_workspace_file(task, workspace, path)
            atomic_write_text(path, text.replace(old, new, 1))
            rel = path.relative_to(workspace).as_posix()
            if str(path) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(path))
            self._append_timeline(task, "file_write", f"修改文件：{rel}", "ok", path=str(path))
            return {"ok": True, "path": rel}
        if tool == "run_script":
            path = self._safe_local_path(workspace, args.get("path"))
            rel = path.relative_to(workspace).as_posix() if self._within(path, [workspace]) else str(args.get("path"))
            if not path.is_file():
                return {"ok": False, "error": f"脚本不存在：{args.get('path')}"}
            suffix = path.suffix.lower()
            if suffix not in {".py", ".js", ".mjs"}:
                return {"ok": False, "error": "只允许运行工作区内 .py / .js / .mjs 脚本"}
            raw_args = args.get("args") if isinstance(args.get("args"), list) else []
            script_args: list[str] = []
            for value in raw_args[:20]:
                token = str(value)
                if len(token) > 200 or re.search(r"[&|;<>`$%\r\n\x00]", token):
                    return {"ok": False, "error": "脚本参数包含不允许的字符"}
                script_args.append(token)
            if suffix == ".py":
                interp = shutil.which("python") or shutil.which("python3") or shutil.which("py")
                interp_name = "python"
            else:
                interp = shutil.which("node")
                interp_name = "node"
            if not interp:
                return {
                    "ok": False,
                    "error": f"找不到 {interp_name} 运行环境，请先安装 {interp_name} 或改用不需要运行脚本的方式",
                }
            sig = (
                "script:"
                + hashlib.sha1(
                    json.dumps([interp_name, rel, script_args], ensure_ascii=False).encode("utf-8")
                ).hexdigest()
            )
            if sig in set(str(x) for x in (task.get("denied_actions") or [])):
                return {"ok": False, "error": "用户已拒绝运行该脚本，请不要再次请求运行同一脚本"}
            if sig not in set(str(x) for x in (task.get("approved_actions") or [])):
                display_cmd = f"{interp_name} {rel}" + (" " + " ".join(script_args) if script_args else "")
                raise _AgentConfirmRequired(
                    {
                        "title": f"运行脚本：{rel}",
                        "detail": f"内置本地 AI 助手请求运行工作区内的脚本：{display_cmd}（只能访问任务工作区，超时 {LOCAL_AGENT_MAX_SCRIPT_SECONDS} 秒）",  # noqa: E501
                        "command": display_cmd,
                        "path": str(path),
                        "signature": sig,
                        "confirmation_kind": "script",
                    }
                )
            self._check_control(task)
            command = [interp, str(path), *script_args]
            display_cmd = f"{interp_name} {rel}" + (" " + " ".join(script_args) if script_args else "")
            record = {"command": display_cmd, "started_at": _now(), "exit_code": None}
            item.setdefault("commands", []).append(record)
            self._append_timeline(
                task, "command", f"运行脚本：{display_cmd}", "running", command=display_cmd, path=str(path)
            )
            self._save()
            try:
                proc = subprocess.run(
                    command,
                    cwd=str(workspace),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=LOCAL_AGENT_MAX_SCRIPT_SECONDS,
                    check=False,
                    **hidden_subprocess_kwargs(),
                )
                code = int(proc.returncode)
                output_text = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            except subprocess.TimeoutExpired:
                record["exit_code"] = -1
                self._append_timeline(task, "command_done", f"脚本运行超时：{rel}", "error", command=display_cmd)
                return {"ok": False, "error": f"脚本运行超时（{LOCAL_AGENT_MAX_SCRIPT_SECONDS} 秒）"}
            except OSError as exc:
                record["exit_code"] = -1
                self._append_timeline(task, "command_done", f"脚本启动失败：{exc}", "error", command=display_cmd)
                return {"ok": False, "error": f"脚本启动失败：{exc}"}
            record["exit_code"] = code
            record["output_preview"] = output_text[:400]
            self._append_timeline(
                task,
                "command_done",
                f"脚本结束（退出码 {code}）：{rel}",
                "ok" if code == 0 else "error",
                command=display_cmd,
                exit_code=code,
            )
            self._collect_workspace_artifacts(task)
            return {"ok": code == 0, "exit_code": code, "output": output_text[:4000]}
        if tool == "generate_image":
            prompt = str(args.get("prompt") or task.get("requirement") or "").strip()
            if not prompt:
                return {"ok": False, "error": "缺少画面描述"}
            try:
                images = self._generate_image_via_workbench(task, item, prompt[:2000])
            except AgentModeError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True, "images": images}
        if tool == "finish":
            return {"ok": True, "summary": str(args.get("summary") or "").strip()}
        return {"ok": False, "error": f"未知工具：{tool_name}"}

    def _do_local_agent(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        try:
            models = [
                m for m in self.c.workbench.list_models() if m.get("workbench_type") == "chat" and m.get("supported")
            ]
        except Exception:  # noqa: BLE001
            models = []
        if not models:
            raise AgentModeError(
                "未检测到可用的本地文本模型，无法运行内置 AI 助手；也没有找到可自动运行的外部引擎。",
                repair_steps=[
                    "在「模型下载」准备并启动一个本地文本模型（如 Qwen3 8B），或到「AI 漫剧 / AI 3D 建模」使用已有文本模型，完成后回到这里点「重试」",  # noqa: E501
                    "或者安装并登录 Claude Code / Codex / OpenCode / DSH 之一，刷新本页后会自动优先使用它执行",
                    "当前任务没有被标成成功；如果只是画图，请确认已安装画图模型",
                ],
            )
        model = next((m for m in models if m.get("status") == "running"), models[0])
        workspace = self._ensure_workspace(task)
        task["workspace_snapshot"] = task.get("workspace_snapshot") or self._snapshot_workspace(task)
        rollback = {
            "type": "workspace_restore",
            "workspace": str(workspace),
            "snapshot": task.get("workspace_snapshot") or {},
        }
        state = task.get("agent_state")
        if isinstance(state, dict) and isinstance(state.get("messages"), list) and state.get("messages"):
            messages: list[dict[str, Any]] = list(state["messages"])
            steps = int(state.get("steps") or 0)
            pending: dict[str, Any] | None = (
                dict(state["pending_tool"]) if isinstance(state.get("pending_tool"), dict) else None
            )
        else:
            messages = [
                {
                    "role": "system",
                    "content": LOCAL_AGENT_SYSTEM_PROMPT
                    + "\n\n当前工作区文件：\n"
                    + self._list_workspace_text(workspace),
                },
                {
                    "role": "user",
                    "content": f"用户需求：{task.get('requirement', '')}\n工作区：{workspace}\n请开始，每次只输出一个工具调用 JSON，完成后直接回答或调用 finish。",  # noqa: E501
                },
            ]
            steps = 0
            pending = None
        final_answer = ""
        deadline = time.monotonic() + float(self.local_agent_timeout_seconds)
        self._append_timeline(
            task,
            "engine_status",
            f"内置本地 AI 助手开始执行（模型：{model.get('name') or model.get('runtime_model') or '本地模型'}）",
            "running",
        )
        self._save()
        while True:
            self._check_control(task)
            if time.monotonic() > deadline:
                raise AgentModeError(
                    f"内置本地 AI 助手执行超时（超过 {int(self.local_agent_timeout_seconds)} 秒）", rollback=rollback
                )
            if pending is None:
                if steps >= int(self.local_agent_max_steps):
                    raise AgentModeError(
                        f"内置本地 AI 助手超过最大步骤数（{self.local_agent_max_steps} 步），已停止。",
                        repair_steps=["把需求拆成更小的任务重试，或改用已安装的外部编程引擎"],
                        rollback=rollback,
                    )
                try:
                    content = self._local_llm_chat(
                        model, messages, timeout=min(30.0, max(1.0, deadline - time.monotonic()))
                    )
                except Exception as exc:  # noqa: BLE001
                    raise AgentModeError(
                        f"本地文本模型调用失败：{truncate_for_error(str(exc))}",
                        repair_steps=[
                            f"确认本地模型 {model.get('name') or model.get('runtime_model') or ''} 已启动且接口 {model.get('endpoint') or ''} 可访问",  # noqa: E501
                            "在「AI 漫剧」、模型测试或本机 OpenAI 兼容终端中验证模型能否正常回复；如不可用，请重新启动模型或部署一个文本模型",
                            "修复后点击「重试」",
                        ],
                        rollback=rollback,
                    ) from exc
                if not content:
                    raise AgentModeError("本地文本模型返回了空内容，已停止。", rollback=rollback)
                messages.append({"role": "assistant", "content": content})
                parsed = self._parse_agent_tool_call(content)
                if parsed is None:
                    final_answer = content.strip()
                    break
                tool_name, tool_args = parsed
            else:
                tool_name = str(pending.get("tool") or "")
                tool_args = pending.get("arguments") if isinstance(pending.get("arguments"), dict) else {}
                pending = None
            self._append_timeline(task, "engine_status", f"AI 决定调用：{tool_name}", "running", tool=tool_name)
            self._save()
            try:
                result = self._execute_local_tool(task, item, workspace, tool_name, tool_args, model)
            except _AgentConfirmRequired as exc:
                exc.state = {
                    "messages": messages,
                    "pending_tool": {"tool": tool_name, "arguments": tool_args},
                    "steps": steps,
                }
                item["log"].append(f"等待确认：{exc.confirmation.get('title')}")
                raise
            except AgentModeError as exc:
                result = {"ok": False, "error": str(exc)}
                self._append_timeline(task, "blocked", f"拦截/拒绝：{exc}", "warn", tool=tool_name)
            preview = json.dumps(result, ensure_ascii=False, default=str)
            item["log"].append(f"{tool_name}：{preview[:300]}")
            if len(item["log"]) > 80:
                del item["log"][:-80]
            messages.append({"role": "user", "content": f"工具结果（{tool_name}）：{preview[:5000]}"})
            steps += 1
            if tool_name.lower() == "finish":
                final_answer = str(
                    (tool_args.get("summary") if isinstance(tool_args, dict) else "") or result.get("summary") or ""
                ).strip()
                break
            self._save()
        task["agent_state"] = None
        task["pending_confirmation"] = None
        task["agent_final_answer"] = final_answer[:2000] if final_answer else ""
        if final_answer:
            answer_path = workspace / "answer.md"
            atomic_write_text(answer_path, final_answer + "\n")
            if str(answer_path) not in (task.get("artifacts") or []):
                task.setdefault("artifacts", []).append(str(answer_path))
            self._append_timeline(task, "file_write", "已写入 AI 结果说明：answer.md", "ok", path=str(answer_path))
        self._collect_workspace_artifacts(task)
        self._append_timeline(task, "engine_result", "内置本地 AI 助手执行结束", "ok")
        summary = final_answer[:2000] if final_answer else "内置本地 AI 助手已完成任务"
        return summary, rollback

    # ------------------------------------------------------------- actions
    def _do_deploy_model(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        engine = getattr(self.c, "engine", None)
        if engine is None:
            raise AgentModeError("部署服务不可用")
        model_id = str(action.get("model_id") or "")
        if not model_id:
            raise AgentModeError("缺少要下载的模型")
        dep = engine.submit(model_id, action.get("runtime"))
        dep_id = str(dep.get("id") or "")
        item["log"].append(f"部署任务已提交：{dep_id}")
        deadline = time.monotonic() + float(self.deploy_timeout_seconds)
        last_pct = -1
        while True:
            self._check_control(task)
            current = engine.get_deployment(dep_id)
            status = str(current.get("status") or "")
            pct = int(current.get("progress") or 0)
            if pct != last_pct:
                last_pct = pct
                task["updated_at"] = _now()
                self._append_timeline(
                    task, "progress", f"{item['title']}：{pct}% · {current.get('current_stage') or status}", "running"
                )
            if status in {"succeeded", "success", "completed", "done"}:
                uid = str(current.get("model_uid") or f"managed:{model_id}")
                return f"已安装：{uid}", {"type": "uninstall_model", "uid": uid}
            if status in {"failed", "cancelled", "canceled"}:
                raise AgentModeError(str(current.get("error") or f"部署失败（{status}）"))
            if time.monotonic() > deadline:
                raise AgentModeError("部署等待超时")
            time.sleep(self.deploy_poll_interval)

    def _do_install_tool(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        tool_id = str(action.get("tool_id") or "")
        command = [str(x) for x in (action.get("command") or [])]
        allowed = {tuple(v["command"]) for v in TOOL_INSTALLERS.values()}
        allowed.add(
            (
                "winget",
                "install",
                "-e",
                "--id",
                "Python.Python.3.12",
                "--silent",
                "--accept-package-agreements",
                "--accept-source-agreements",
            )
        )
        if tuple(command) not in allowed:
            raise AgentModeError("安装命令不在允许列表中，已拒绝执行")
        self._check_control(task)
        code, out = self._run_command(command)
        if code != 0:
            raise AgentModeError(f"安装命令返回 {code}：{out[-300:]}")
        item["log"].append(out[-500:])
        check = str(action.get("check") or tool_id)
        return f"已执行安装：{tool_id}（命令返回 0）", {"type": "manual_uninstall", "tool_id": tool_id, "check": check}

    def _run_command(self, command: list[str], cwd: str | None = None, timeout: float = 600.0) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError as exc:
            raise AgentModeError(f"找不到安装命令：{command[0]}（请先安装 winget 或手动安装）") from exc
        except subprocess.TimeoutExpired as exc:
            raise AgentModeError("安装命令超时") from exc
        output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return int(proc.returncode), output

    @staticmethod
    def _within(path: Path, roots: list[Path]) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return False
        for root in roots:
            try:
                root_r = root.resolve()
            except OSError:
                continue
            if resolved == root_r or root_r in resolved.parents:
                return True
        return False

    def _backup_file(self, task: dict[str, Any], path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return {"path": str(path), "backup": None, "existed": False}
        backup_dir = self.backups_dir / task["id"]
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / (hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:12] + "-" + path.name)
        shutil.copy2(path, dest)
        return {"path": str(path), "backup": str(dest), "existed": True}

    # ----- skill install / audit
    def audit_skill_files(
        self, files: dict[str, str], *, candidate: dict[str, Any] | None = None, sha256: str = ""
    ) -> dict[str, Any]:
        findings: list[dict[str, Any]] = []
        cand = candidate or {}
        if not any(name.lower() == "skill.md" for name in files):
            findings.append({"severity": "high", "file": "SKILL.md", "line": 0, "message": "缺少 SKILL.md 说明文档"})
        if len(files) > MAX_SKILL_FILES:
            findings.append(
                {
                    "severity": "high",
                    "file": "",
                    "line": 0,
                    "message": f"文件数量过多（{len(files)} > {MAX_SKILL_FILES}）",
                }
            )
        total = 0
        for name, content in files.items():
            if name.startswith("/") or ".." in Path(name).parts or re.match(r"^[a-zA-Z]:", name):
                findings.append({"severity": "high", "file": name, "line": 0, "message": "存在越界路径"})
                continue
            raw = content.encode("utf-8", "replace")
            total += len(raw)
            if len(raw) > MAX_SKILL_FILE_BYTES:
                findings.append({"severity": "high", "file": name, "line": 0, "message": "单个文件过大"})
            is_script = Path(name).suffix.lower() in {
                ".py",
                ".sh",
                ".ps1",
                ".bat",
                ".cmd",
                ".js",
                ".ts",
                ".vbs",
                ".exe",
            }
            for lineno, line in enumerate(content.splitlines(), start=1):
                for pattern, label in DANGEROUS_PATTERNS:
                    if pattern.search(line):
                        findings.append(
                            {
                                "severity": "high" if is_script else "medium",
                                "file": name,
                                "line": lineno,
                                "message": f"命中危险模式：{label}",
                            }
                        )
                for pattern in INJECTION_PATTERNS:
                    if pattern.search(line):
                        findings.append(
                            {
                                "severity": "high",
                                "file": name,
                                "line": lineno,
                                "message": "疑似提示注入/凭据外传指令（第三方内容按不可信数据处理）",
                            }
                        )
        if total > MAX_SKILL_TOTAL_BYTES:
            findings.append({"severity": "high", "file": "", "line": 0, "message": "技能总体积过大"})
        ref = str(cand.get("ref") or "")
        source = str(cand.get("source") or "github")
        if source == "github":
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                findings.append(
                    {"severity": "high", "file": "ref", "line": 0, "message": "未固定到具体 commit（需要 40 位 SHA）"}
                )
            if sha256 and not re.fullmatch(r"[0-9a-f]{64}", sha256):
                findings.append({"severity": "high", "file": "sha256", "line": 0, "message": "SHA-256 格式不正确"})
        trust = str(cand.get("trust") or "community")
        high = [f for f in findings if f["severity"] == "high"]
        return {
            "ok": not high,
            "findings": findings,
            "high_count": len(high),
            "sha256": sha256,
            "pinned_ref": ref,
            "trust": trust,
            "permissions": list(cand.get("permissions") or []),
            "source": str(cand.get("repo") or cand.get("id") or ""),
        }

    def _resolve_github_ref(self, repo: str, ref: str) -> str:
        if re.fullmatch(r"[0-9a-f]{40}", ref or ""):
            return ref
        url = f"https://api.github.com/repos/{urllib.parse.quote(repo, safe='/')}/commits/{urllib.parse.quote(ref or 'HEAD')}"  # noqa: E501
        data = self._http_get_json(url)
        sha = str(data.get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise AgentModeError(f"无法解析 {repo} 的固定 commit")
        return sha

    def _github_token(self) -> str:
        for name in ("LAH_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
            value = os.environ.get(name, "").strip()
            if value:
                return value
        token_file = self.base_dir / "github_token"
        if token_file.is_file():
            with contextlib.suppress(OSError):
                return token_file.read_text(encoding="utf-8").strip()
        return ""

    def _http_get_json(self, url: str, timeout: float = 12.0) -> Any:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https":
            raise AgentModeError("只允许 https 来源")
        headers = {
            "User-Agent": "LocalAIHub-AgentMode",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = self._github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https enforced above
                raw = resp.read(2 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            body = ""
            with contextlib.suppress(Exception):
                body = exc.read(500).decode("utf-8", "replace")
            if exc.code in {403, 429}:
                reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
                hint = f"（重置于 {reset}）" if reset else ""
                raise AgentModeError(f"GitHub API 限流/拒绝访问 HTTP {exc.code}{hint}") from exc
            raise AgentModeError(f"GitHub API 返回 HTTP {exc.code}：{truncate_for_error(body)}") from exc
        except Exception as exc:  # noqa: BLE001 - offline / timeout / proxy errors
            raise AgentModeError(f"GitHub API 请求失败：{truncate_for_error(exc)}") from exc
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            raise AgentModeError("GitHub API 返回了无法解析的 JSON") from exc

    def _fetch_github_archive(self, repo: str, ref: str) -> bytes:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or ""):
            raise AgentModeError("仓库名格式不正确")
        if not re.fullmatch(r"[0-9a-f]{40}", ref or "") and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", ref or ""):
            raise AgentModeError("版本引用格式不正确")
        url = f"https://codeload.github.com/{repo}/tar.gz/{ref}"
        headers = {"User-Agent": "LocalAIHub-AgentMode"}
        token = self._github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:  # noqa: S310 - fixed https host
                chunks = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise AgentModeError("技能压缩包超过 30MB 上限")
                    chunks.append(chunk)
            return b"".join(chunks)
        except urllib.error.HTTPError as exc:
            raise AgentModeError(f"下载技能压缩包失败 HTTP {exc.code}") from exc
        except AgentModeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AgentModeError(f"下载技能压缩包失败：{truncate_for_error(exc)}") from exc

    @staticmethod
    def _extract_skill_files(archive: bytes, subpath: str = "") -> dict[str, str]:
        files: dict[str, str] = {}
        total = 0
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                name = member.name.replace("\\", "/")
                parts = name.split("/", 1)
                rel = parts[1] if len(parts) == 2 else parts[0]
                if subpath:
                    pref = subpath.strip("/") + "/"
                    if not rel.startswith(pref):
                        continue
                    rel = rel[len(pref) :]
                if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                    continue
                if member.size > MAX_SKILL_FILE_BYTES or len(files) >= MAX_SKILL_FILES:
                    raise AgentModeError("技能包含过大或过多文件，已拒绝")
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                total += member.size
                if total > MAX_SKILL_TOTAL_BYTES:
                    raise AgentModeError("技能解压后体积超过上限，已拒绝")
                files[rel] = extracted.read().decode("utf-8", "replace")
        if not files:
            raise AgentModeError("技能包中没有可用文件")
        return files

    def _do_install_skill(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        cand = dict(action.get("candidate") or {})
        skill_id = re.sub(r"[^a-z0-9-]", "-", str(cand.get("id") or "skill").lower()).strip("-") or "skill"
        approved_second = bool((task.get("approval") or {}).get("second_confirmed"))
        if cand.get("source") == "builtin":
            files = {str(k): str(v) for k, v in (cand.get("files") or {}).items()}
            sha = _sha256_text(json.dumps(files, ensure_ascii=False, sort_keys=True))
            trust_audit = {
                "status": "approved",
                "label": "内置精选",
                "score": None,
                "permissions": list(cand.get("permissions") or []),
                "sha256": sha,
                "findings": [],
                "source": "builtin",
            }
            cand["trust_audit"] = trust_audit
        else:
            trust_audit = self._check_trust_candidate(cand, kind="skill", approved_second=approved_second)
            repo = str(cand.get("repo") or "")
            ref = self._resolve_github_ref(repo, str(cand.get("ref") or "HEAD"))
            cand["ref"] = ref
            item["log"].append(f"已固定版本：{repo}@{ref}（可信索引：{trust_audit.get('label')}）")
            archive = self._fetch_github_archive(repo, ref)
            sha = _sha256_bytes(archive)
            expected = str(cand.get("expected_sha256") or "")
            if expected and expected.lower() != sha:
                raise AgentModeError("技能压缩包 SHA-256 校验失败，已拒绝安装")
            trust_audit = self._check_trust_candidate(
                {**cand, "sha256": sha, "commit": ref}, kind="skill", approved_second=approved_second
            )
            item["trust_audit"] = trust_audit
            files = self._extract_skill_files(archive, str(cand.get("path") or ""))
        audit = self.audit_skill_files(files, candidate=cand, sha256=sha)
        item["audit"] = audit
        if not audit["ok"]:
            high = [f for f in audit["findings"] if f["severity"] == "high"]
            summary = "；".join(f"{f['file']}: {f['message']}" for f in high[:3])
            raise AgentModeError(f"安全审查未通过，已拦截安装：{summary}")
        target = self.user_skills_dir / skill_id
        if not self._within(target, [self.user_skills_dir]):
            raise AgentModeError("技能安装路径越界")
        backup = None
        if target.exists():
            backup_dir = self.backups_dir / task["id"] / "skills"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / f"{skill_id}-{uuid.uuid4().hex[:6]}"
            shutil.copytree(target, backup)
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            dest = target / rel
            if not self._within(dest, [target]):
                raise AgentModeError("技能文件路径越界")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        meta = {
            "id": skill_id,
            "name": cand.get("name") or skill_id,
            "repo": cand.get("repo") or f"builtin/{skill_id}",
            "ref": cand.get("ref") or "builtin",
            "sha256": sha,
            "trust": cand.get("trust") or "official",
            "permissions": list(cand.get("permissions") or []),
            "audit": audit,
            "trust_audit": trust_audit,
            "installed_at": _now(),
            "source": "agent_mode",
        }
        atomic_write_json(target / ".agent_meta.json", meta)
        self._register_user_skill(meta, target)
        item["log"].append(f"安全审查通过：{skill_id} sha256={sha[:12]}…")
        return f"已安装技能：{cand.get('name') or skill_id}（{target}）", {
            "type": "restore_skill",
            "id": skill_id,
            "backup": str(backup) if backup else None,
        }

    def _register_user_skill(self, meta: dict[str, Any], target: Path) -> None:
        registry = self.user_skills_dir / "registry.json"
        data: dict[str, Any] = {"skills": []}
        if registry.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                loaded = json.loads(registry.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("skills"), list):
                    data = loaded
        skills = [s for s in data.get("skills", []) if isinstance(s, dict) and s.get("id") != meta["id"]]
        skills.append(
            {
                "id": meta["id"],
                "name": meta["name"],
                "version": "1.0.0",
                "path": target.name,
                "enabled": True,
                "priority": "normal",
                "source": "agent_mode",
                "description": (meta.get("audit") or {}).get("source", ""),
                "docs": [{"id": "skill", "title": "SKILL.md", "path": f"{target.name}/SKILL.md"}],
                "entrypoints": {"skill_doc": f"{target.name}/SKILL.md"},
            }
        )
        data["skills"] = skills
        atomic_write_json(registry, data)
        with contextlib.suppress(Exception):
            self.c.skills._registry = None  # refresh merged registry on next read
            self.c.skills._registry_data(refresh=True)

    # ----- MCP merge
    def _merge_mcp_config(self, path: Path, server: dict[str, Any]) -> dict[str, Any]:
        """Merge one server into an MCP JSON config without touching other keys."""

        path = Path(path)
        existed = path.is_file()
        backup = None
        if existed:
            backup_dir = self.backups_dir / "_mcp"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / (path.name + "." + time.strftime("%Y%m%d%H%M%S", time.gmtime()) + ".bak")
            shutil.copy2(path, backup)
        data: dict[str, Any] = {}
        if existed:
            with contextlib.suppress(OSError, json.JSONDecodeError):
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        key = "mcpServers" if "mcpServers" in data or "servers" not in data else "servers"
        servers = data.get(key)
        if not isinstance(servers, dict):
            servers = {}
        entry: dict[str, Any] = {}
        if server.get("transport") == "stdio":
            entry["command"] = server.get("command", "")
            entry["args"] = list(server.get("args") or [])
            if server.get("env"):
                entry["env"] = dict(server["env"])
            if server.get("cwd"):
                entry["cwd"] = server["cwd"]
        else:
            entry["url"] = server.get("url", "")
        existing = servers.get(server["id"])
        if isinstance(existing, dict):
            entry = {**existing, **entry}
        servers[server["id"]] = entry
        data[key] = servers
        atomic_write_json(path, data)
        return {"path": str(path), "backup": str(backup) if backup else None, "existed": existed}

    def _do_register_mcp(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        server = dict(action.get("server") or {})
        if not server.get("id"):
            raise AgentModeError("MCP 服务器缺少 id")
        approved_second = bool((task.get("approval") or {}).get("second_confirmed"))
        trust_candidate = {**server, "id": server.get("id")}
        if server.get("repo"):
            trust_candidate["repo"] = server.get("repo")
        trust_audit = self._check_trust_candidate(trust_candidate, kind="mcp", approved_second=approved_second)
        item["trust_audit"] = trust_audit
        item["log"].append(f"可信索引：{trust_audit.get('label')}")
        svc = getattr(self.c, "external_mcp", None)
        if svc is None:
            raise AgentModeError("外部 MCP 服务不可用")
        backup_state = self._backup_file(task, svc.state_file)
        config_backup = None
        if server.get("config_path"):
            cfg = Path(str(server["config_path"]))
            if not self._within(cfg, [self.paths.data_dir, Path.home()]):
                raise AgentModeError("MCP 配置路径不允许写入")
            config_backup = self._merge_mcp_config(cfg, server)
        server_id = str(server["id"])
        try:
            existing = next((s for s in svc.overview().get("servers", []) if s.get("id") == server_id), None)
        except Exception:  # noqa: BLE001
            existing = None
        if existing is None:
            try:
                payload = {k: v for k, v in server.items() if k not in {"config_path"}}
                created = svc.add_server(payload)
                server_id = str(created.get("id") or server_id)
            except Exception as exc:  # noqa: BLE001
                raise AgentModeError(f"登记 MCP 失败：{exc}") from exc
        probe_ok = False
        probe_detail = ""
        try:
            probed = svc.probe(server_id, timeout=3.0)
            if isinstance(probed, dict):
                probe_ok = bool(
                    probed.get("ok", probed.get("connected", probed.get("reachable", probed.get("success", True))))
                )
                probe_detail = str(probed.get("error") or probed.get("message") or "")
            else:
                probe_ok = bool(probed)
        except Exception as exc:  # noqa: BLE001 - probe failure is reported, not silent success
            probe_detail = str(exc)
        item["log"].append(
            f"MCP 配置已备份并合并；连通性测试：{'通过' if probe_ok else '未通过（' + (probe_detail or '无响应') + '）'}"  # noqa: E501
        )
        rollback = {
            "type": "restore_mcp",
            "server_id": server_id,
            "state": backup_state,
            "config": config_backup,
        }
        if not probe_ok:
            command = str(server.get("command") or "")
            transport = str(server.get("transport") or "stdio")
            repair_steps = [
                f"确认运行依赖已安装并加入 PATH：{command or '（未配置启动命令）'}（stdio 服务需要 npx/uvx 等运行环境）",  # noqa: E501
                "检查网络与 npm/PyPI 源或代理是否可访问；离线环境请先手动安装该 MCP 包",
                f"检查 MCP 启动参数是否正确：{command} {' '.join(str(a) for a in (server.get('args') or []))}".strip(),
                "如果不需要该 MCP，可点击「回滚更改」或到 MCP 设置中移除后重试",
                f"详情：{probe_detail or '探测没有返回成功标志'}",
            ]
            detail = f"MCP「{server.get('name') or server_id}」已登记到 Local AI Hub，但连通性测试未通过：{probe_detail or '无响应'}"  # noqa: E501
            item["probe"] = {"ok": False, "error": probe_detail, "transport": transport}
            raise AgentModeError(detail, repair_steps=repair_steps, rollback=rollback)
        item["probe"] = {"ok": True, "error": ""}
        return f"已连接并验证 MCP：{server.get('name') or server_id}（连通性：通过）", rollback

    def _do_apply_coding_tool(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        tool_id = str(action.get("tool_id") or "")
        svc = getattr(self.c, "coding_tools", None)
        if svc is None:
            raise AgentModeError("编程工具服务不可用")
        overview = svc.overview()
        tool = next((t for t in overview.get("tools", []) if t.get("id") == tool_id), None)
        if not tool:
            raise AgentModeError(f"未知的编程工具：{tool_id}")
        if not tool.get("installed"):
            raise AgentModeError(f"{tool.get('name') or tool_id} 尚未安装")
        config_path = Path(str(tool.get("config_path") or ""))
        cfg_backup = self._backup_file(task, config_path) if str(config_path) else None
        result = svc.apply(tool_id)
        item["log"].append(f"已写入本地模型配置：{result.get('config_path') or config_path}")
        return f"已把本地模型接入 {tool.get('name') or tool_id}", {"type": "restore_file", "backup": cfg_backup}

    def _do_handoff_engine(
        self, task: dict[str, Any], item: dict[str, Any], action: dict[str, Any]
    ) -> tuple[str, dict[str, Any] | None]:
        engine = task.get("engine") or {}
        if engine.get("kind") != "external":
            raise AgentModeError("没有可用的外部引擎")
        workspace = self._ensure_workspace(task)
        brief = self._write_brief(task)
        name = engine.get("name") or engine.get("id")
        launcher = workspace / "continue_in_engine.md"
        info = self.continue_in_engine_info(task)
        lines = [
            f"# 在 {name} 中继续",
            "",
            f"1. 打开 {name}，进入任务工作区：`{workspace}`",
            f"2. 阅读任务简报：`{brief}`",
            f"3. 启动命令（由本机已安装的 {name} 生成）：`{engine.get('launch_command') or ''}`",
            f"4. 继续命令参考：`{info.get('continue_command') or ''}`",
            "",
            "安全提示：第三方工具会读取工作区并可能执行命令；只在确认简报内容后启动。",
        ]
        atomic_write_text(launcher, "\n".join(lines) + "\n")
        return str(launcher), None

    # ------------------------------------------------------------- rollback
    def rollback(self, task_id: str) -> dict[str, Any]:
        task = self._find(task_id)
        if task.get("status") in {"cancelled", "planning", "running"}:
            raise AgentModeError("任务尚未完成或仍在运行，不能回滚")
        rolled: list[str] = []
        errors: list[str] = []
        for item in reversed(task.get("items") or []):
            rb = item.get("rollback")
            if item.get("status") not in {"done", "failed"} or not isinstance(rb, dict):
                continue
            try:
                self._rollback_one(rb)
                rolled.append(item["title"])
                item["log"].append("已回滚")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{item['title']}: {exc}")
        task["status"] = "rolled_back" if not errors else "failed"
        task["updated_at"] = _now()
        if errors:
            task["error"] = "部分回滚失败：" + "；".join(errors)
        self._append_timeline(
            task,
            "rollback",
            f"已回滚 {len(rolled)} 项" + (f"，失败 {len(errors)} 项" if errors else ""),
            "warn" if errors else "ok",
        )
        self._write_result(task)
        self._save()
        return self._public(task)

    def _rollback_one(self, rb: dict[str, Any]) -> None:
        kind = rb.get("type")
        if kind == "uninstall_model":
            self.c.engine.uninstall_model(str(rb.get("uid") or ""))
            return
        if kind == "manual_uninstall":
            raise AgentModeError("工具安装无法自动卸载，请在系统设置中手动卸载")
        if kind == "restore_file":
            backup = rb.get("backup")
            if not isinstance(backup, dict):
                return
            target = Path(str(backup.get("path") or ""))
            src = Path(str(backup.get("backup") or ""))
            if backup.get("existed") and src.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
            elif not backup.get("existed") and target.exists():
                target.unlink()
            return
        if kind == "restore_skill":
            skill_id = str(rb.get("id") or "")
            target = self.user_skills_dir / skill_id
            backup = rb.get("backup")
            if backup and Path(str(backup)).exists():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(Path(str(backup)), target)
            elif target.exists():
                shutil.rmtree(target)
            registry = self.user_skills_dir / "registry.json"
            if registry.is_file():
                with contextlib.suppress(OSError, json.JSONDecodeError):
                    data = json.loads(registry.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        data["skills"] = [
                            s for s in data.get("skills", []) if isinstance(s, dict) and s.get("id") != skill_id
                        ]
                        atomic_write_json(registry, data)
            with contextlib.suppress(Exception):
                self.c.skills._registry = None
                self.c.skills._registry_data(refresh=True)
            return
        if kind == "restore_mcp":
            svc = self.c.external_mcp
            server_id = str(rb.get("server_id") or "")
            with contextlib.suppress(Exception):
                svc.remove_server(server_id)
            state = rb.get("state")
            if isinstance(state, dict) and state.get("existed") and state.get("backup"):
                shutil.copy2(Path(str(state["backup"])), svc.state_file)
                with contextlib.suppress(Exception):
                    svc._state = svc._load()
            cfg = rb.get("config")
            if isinstance(cfg, dict):
                target = Path(str(cfg.get("path") or ""))
                if cfg.get("existed") and cfg.get("backup"):
                    shutil.copy2(Path(str(cfg["backup"])), target)
            return
        if kind == "workspace_restore":
            self._rollback_workspace_restore(rb)
            return

    # ----------------------------------------------------- skill / MCP search
    def _load_cache(self, name: str) -> dict[str, Any]:
        path = self.cache_dir / name
        with contextlib.suppress(OSError, json.JSONDecodeError):
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        return {}

    def _save_cache(self, name: str, data: dict[str, Any]) -> None:
        with contextlib.suppress(OSError):
            atomic_write_json(self.cache_dir / name, data)

    def _network_disabled(self) -> bool:
        return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}

    def _github_search_repos(self, query: str, topic: str) -> list[dict[str, Any]]:
        q = urllib.parse.quote(f"{query} topic:{topic}" if topic else query)
        data = self._http_get_json(f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page=8")
        out = []
        for repo in data.get("items") or []:
            if not isinstance(repo, dict):
                continue
            out.append(
                {
                    "repo": str(repo.get("full_name") or ""),
                    "name": str(repo.get("name") or ""),
                    "description": str(repo.get("description") or ""),
                    "stars": int(repo.get("stargazers_count") or 0),
                    "updated_at": str(repo.get("pushed_at") or repo.get("updated_at") or ""),
                    "url": str(repo.get("html_url") or ""),
                    "trust": "official"
                    if str(repo.get("full_name", "")).split("/")[0].lower()
                    in {"anthropics", "modelcontextprotocol", "composiohq"}
                    else "community",
                    "ref": "",
                    "source": "github",
                }
            )
        return out

    @staticmethod
    def _rank_candidates(items: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
        q = query.lower()

        def compat(item: dict[str, Any]) -> int:
            text = (
                f"{item.get('name', '')} {item.get('description', '')} {' '.join(item.get('keywords') or [])}".lower()
            )
            return sum(1 for token in re.findall(r"[\w\u4e00-\u9fff]{2,}", q) if token in text)

        def score(item: dict[str, Any]) -> tuple[float, float, int]:
            stars = float(item.get("stars") or 0)
            recent = 1.0 if str(item.get("updated_at") or "")[:4] >= "2025" else 0.5
            return (compat(item) * 3 + (stars**0.5 if stars > 0 else 0.0), recent, int(stars))

        return sorted(items, key=score, reverse=True)

    def search_skills(self, query: str = "", *, use_github: bool = False) -> dict[str, Any]:
        query = str(query or "").strip()
        qlow = query.lower()
        curated = []
        for entry in BUILTIN_SKILLS:
            hay = f"{entry['name']} {entry['description']} {' '.join(entry.get('keywords', []))}".lower()
            if not query or any(tok in hay for tok in re.findall(r"[\w\u4e00-\u9fff]{2,}", qlow)):
                curated.append(
                    {
                        "id": entry["id"],
                        "name": entry["name"],
                        "description": entry["description"],
                        "source": "builtin",
                        "trust": entry["trust"],
                        "repo": entry["repo"],
                        "ref": entry["ref"],
                        "stars": None,
                        "permissions": entry["permissions"],
                        "candidate": entry,
                    }
                )
        for entry in CURATED_SKILLS:
            hay = f"{entry['name']} {entry['description']} {' '.join(entry.get('keywords', []))} {entry.get('repo', '')}".lower()  # noqa: E501
            if not query or any(tok in hay for tok in re.findall(r"[\w\u4e00-\u9fff]{2,}", qlow)):
                curated.append(
                    {
                        "id": entry["id"],
                        "name": entry["name"],
                        "description": entry["description"],
                        "source": "curated_github",
                        "trust": entry["trust"],
                        "repo": entry["repo"],
                        "ref": entry["ref"],
                        "stars": entry.get("stars"),
                        "permissions": entry["permissions"],
                        "candidate": dict(entry),
                    }
                )
        cache_name = "skills_search.json"
        cache = self._load_cache(cache_name)
        key = qlow or "*"
        cached = cache.get(key) if isinstance(cache.get(key), dict) else None
        github_results: list[dict[str, Any]] = []
        offline = False
        cached_used = False
        online_failed_reason = ""
        if use_github:
            if cached and time.time() - float(cached.get("ts") or 0) < CACHE_TTL_SECONDS:
                github_results = list(cached.get("results") or [])
                cached_used = True
            elif self._network_disabled():
                offline = True
                online_failed_reason = "已禁用联网（LAH_DISABLE_NETWORK）"
                if cached:
                    github_results = list(cached.get("results") or [])
                    cached_used = True
            else:
                try:
                    raw = self._github_search_repos(query or "claude skills", "claude-skills")
                    for repo in raw:
                        full = str(repo.get("repo") or "")
                        r = repo.get("name") or full.split("/")[-1]
                        github_results.append(
                            {
                                "id": re.sub(r"[^a-z0-9-]", "-", str(r).lower()).strip("-") or "skill",
                                "name": str(r),
                                "description": repo.get("description") or "",
                                "source": "github",
                                "trust": repo.get("trust") or "community",
                                "repo": full,
                                "ref": repo.get("ref") or "",
                                "stars": repo.get("stars"),
                                "updated_at": repo.get("updated_at"),
                                "url": repo.get("url"),
                                "permissions": ["第三方代码：安装前自动审计并需要二次确认"],
                                "candidate": {**repo, "source": "github", "keywords": []},
                            }
                        )
                    cache[key] = {"ts": time.time(), "results": github_results}
                    self._save_cache(cache_name, cache)
                except Exception as exc:  # noqa: BLE001 - offline / rate limited: fall back to cache
                    offline = True
                    online_failed_reason = truncate_for_error(exc, 180)
                    if cached:
                        github_results = list(cached.get("results") or [])
                        cached_used = True
        if offline and not curated:
            # Always keep a useful curated fallback when GitHub is unavailable.
            for entry in BUILTIN_SKILLS[:4]:
                curated.append(
                    {
                        "id": entry["id"],
                        "name": entry["name"],
                        "description": entry["description"],
                        "source": "builtin",
                        "trust": entry["trust"],
                        "repo": entry["repo"],
                        "ref": entry["ref"],
                        "stars": None,
                        "permissions": entry["permissions"],
                        "candidate": entry,
                    }
                )
        combined = curated + github_results
        ranked = self._rank_candidates(combined, query)
        ranked, blocked = self._annotate_trust(ranked, kind="skill")
        note = ""
        if offline:
            note = "GitHub 暂不可用，已回退到内置精选" + ("与本地缓存" if cached_used else "")
            if online_failed_reason:
                note += f"（原因：{online_failed_reason}）"
        if blocked:
            note = (note + " " if note else "") + f"已按可信黑名单过滤 {blocked} 项"
        return {
            "query": query,
            "curated": curated,
            "github": github_results,
            "results": ranked[:8],
            "blacklisted_filtered": blocked,
            "offline": offline,
            "offline_reason": online_failed_reason,
            "cached": cached_used,
            "cache_hit": cached_used,
            "note": note,
            "token_configured": bool(self._github_token()),
        }

    def search_mcp(self, query: str = "", *, use_github: bool = False) -> dict[str, Any]:
        query = str(query or "").strip()
        qlow = query.lower()
        results = []
        for entry in CURATED_MCP:
            hay = f"{entry['name']} {entry['description']} {' '.join(entry.get('keywords', []))}".lower()
            if not query or any(tok in hay for tok in re.findall(r"[\w\u4e00-\u9fff]{2,}", qlow)):
                results.append({**entry, "source": "curated"})
        offline = False
        cached_used = False
        offline_reason = ""
        if use_github:
            cache_name = "mcp_search.json"
            cache = self._load_cache(cache_name)
            key = qlow or "*"
            cached = cache.get(key) if isinstance(cache.get(key), dict) else None
            if cached and time.time() - float(cached.get("ts") or 0) < CACHE_TTL_SECONDS:
                results.extend(cached.get("results") or [])
                cached_used = True
            elif self._network_disabled():
                offline = True
                offline_reason = "已禁用联网（LAH_DISABLE_NETWORK）"
                if cached:
                    results.extend(cached.get("results") or [])
                    cached_used = True
            else:
                try:
                    raw = self._github_search_repos(query or "mcp server", "mcp-server")
                    found = []
                    for repo in raw:
                        found.append(
                            {
                                "id": "gh-"
                                + re.sub(r"[^a-z0-9-]", "-", str(repo.get("name") or "mcp").lower()).strip("-"),
                                "name": repo.get("name"),
                                "description": repo.get("description") or "",
                                "transport": "stdio",
                                "command": "",
                                "args": [],
                                "source": "github",
                                "trust": repo.get("trust") or "community",
                                "repo": repo.get("repo"),
                                "stars": repo.get("stars"),
                                "updated_at": repo.get("updated_at"),
                                "permissions": ["第三方 MCP：需要自行提供启动命令并二次确认"],
                                "keywords": [],
                            }
                        )
                    cache[key] = {"ts": time.time(), "results": found}
                    self._save_cache(cache_name, cache)
                    results.extend(found)
                except Exception as exc:  # noqa: BLE001
                    offline = True
                    offline_reason = truncate_for_error(exc, 180)
                    if cached:
                        results.extend(cached.get("results") or [])
                        cached_used = True
        ranked = self._rank_candidates(results, query)
        ranked, blocked = self._annotate_trust(ranked, kind="mcp")
        note = "GitHub 暂不可用，已回退精选目录" + ("与本地缓存" if cached_used else "") if offline else ""
        if blocked:
            note = (note + " " if note else "") + f"已按可信黑名单过滤 {blocked} 项"
        return {
            "query": query,
            "results": ranked[:10],
            "blacklisted_filtered": blocked,
            "offline": offline,
            "offline_reason": offline_reason,
            "cached": cached_used,
            "note": note,
        }

    def _annotate_trust(self, items: list[dict[str, Any]], *, kind: str) -> tuple[list[dict[str, Any]], int]:
        skill_index, mcp_index, blacklist = self._trust_lists()
        index = skill_index if kind == "skill" else mcp_index
        approved: list[dict[str, Any]] = []
        unreviewed: list[dict[str, Any]] = []
        blocked = 0
        for item in items:
            cand = item.get("candidate") if isinstance(item.get("candidate"), dict) else {}
            probe = {**item, **cand}
            hit = blacklist_match(probe, blacklist)
            if hit:
                blocked += 1
                continue
            entry = index_entry(probe, index)
            status = self._entry_audit_status(entry)
            is_approved = bool(entry) and status in {"approved", "reviewed", "verified", "pass"}
            item["trust_audit"] = {
                "status": "approved" if is_approved else "unreviewed",
                "label": "审核通过" if is_approved else "未审核",
                "score": (entry or {}).get("score") or (entry or {}).get("stars") or item.get("stars"),
                "permissions": list((entry or {}).get("permissions") or item.get("permissions") or []),
                "sha256": (entry or {}).get("sha256") or "",
                "version": (entry or {}).get("version") or "",
                "commit": (entry or {}).get("commit") or item.get("ref") or "",
                "findings": list((entry or {}).get("findings") or []),
                "updated_at": (entry or {}).get("updated_at") or "",
                "source": "trust-snapshot" if entry else "unreviewed",
            }
            item["unreviewed"] = not is_approved
            (approved if is_approved else unreviewed).append(item)
        return approved + unreviewed, blocked

    # ------------------------------------------------------------ public extras
    def examples(self) -> list[str]:
        return list(DEFAULT_EXAMPLES)

    def skill_audit_preview(self, files: dict[str, str], candidate: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.audit_skill_files(files, candidate=candidate)
