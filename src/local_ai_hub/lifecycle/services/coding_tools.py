"""Connect the local text model to mainstream coding agents and CLIs.

The hub never overwrites a user's existing tool configuration silently: every
change is backed up next to the original file (``*.local-ai-hub.bak``) and a
ready-to-run launcher script is generated under ``<data_dir>/integrations``.
Supported tools:

* DSH (DeepSeek Harness) — profile patch ``cordis.patch.yml``
* Claude Code — isolated ``settings-local-ai-hub.json`` + launcher
* Codex CLI / desktop — ``~/.codex/config.toml`` custom model provider
* OpenClaw — ``~/.openclaw/openclaw.json`` provider + default model
* OpenCode — ``~/.config/opencode/opencode.json`` provider + default model
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from local_ai_hub.fsutil import mask_secret
from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.deploy.runner import http_request
from local_ai_hub.lifecycle.services.settings_service import SettingsService

TOOL_IDS = ("dsh", "claude_code", "codex", "openclaw", "opencode")
PROVIDER_ID = "local-ai-hub"
DSH_PROVIDER_ID = "local-llamacpp"
BACKUP_SUFFIX = ".local-ai-hub.bak"
CLAUDE_SETTINGS_NAME = "settings-local-ai-hub.json"

TOOL_DESCRIPTIONS = {
    "dsh": "DeepSeek Harness 桌面端 / dsh CLI，写入 profile 的 cordis.patch.yml（openai-completions，llama-server 可直接用）。",
    "claude_code": "Claude Code CLI，通过独立 --settings 配置接入（Anthropic Messages 协议）；llama-server 只提供 OpenAI 兼容接口，需额外搭配 Anthropic→OpenAI 翻译代理（如 claude-code-router / LiteLLM）才能对话。",
    "codex": "OpenAI Codex CLI / 桌面端，写入 ~/.codex/config.toml 自定义模型提供方（wire_api=chat，llama-server 可直接用）。",
    "openclaw": "OpenClaw 网关，写入 ~/.openclaw/openclaw.json 默认模型（openai-completions，llama-server 可直接用）。",
    "opencode": "OpenCode CLI，写入 ~/.config/opencode/opencode.json 自定义 provider（openai-compatible，llama-server 可直接用）。",
}

INSTALL_HINTS = {
    "dsh": "安装 DeepSeek Harness 桌面应用或 dsh CLI",
    "claude_code": "npm install -g @anthropic-ai/claude-code",
    "codex": "安装 OpenAI Codex CLI 或桌面端",
    "openclaw": "npm install -g openclaw",
    "opencode": "npm install -g opencode-ai",
}


class CodingToolsError(ValueError):
    """User-facing coding-tool integration error."""


def _which(name: str) -> str | None:
    try:
        return shutil.which(name)
    except OSError:
        return None


def _root_candidates() -> list[Path]:
    """Existing fixed-drive roots, used only for well-known app layouts."""

    if os.name != "nt":
        return []
    try:
        listdrives = getattr(os, "listdrives", None)
        raw = list(listdrives()) if callable(listdrives) else [f"{x}:\\" for x in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    except OSError:
        raw = [f"{x}:\\" for x in "CDEFGHIJKLMNOPQRSTUVWXYZ"]
    return [Path(item) for item in raw if Path(item).is_dir()]


_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+\-/]{0,95}$")
_UNSAFE_BATCH_CHARS = ('"', "%", "\r", "\n", "\x00")


def _safe_model_alias(alias: str) -> str:
    """Validate a model alias used in launcher / config writing; reject shell/batch metacharacters."""

    text = str(alias or "").strip()
    if not _ALIAS_RE.match(text):
        raise CodingToolsError("模型别名包含不支持的字符（仅允许字母、数字和 . _ : @ + - /，最长 96 字符）")
    return text


def _normalize_server_url(raw: str | None) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        url = "http://127.0.0.1:8081"
    if url.endswith("/v1"):
        url = url[:-3]
    if not url.startswith(("http://", "https://")):
        raise CodingToolsError("本地模型服务地址必须以 http:// 或 https:// 开头")
    return url


def _probe_openai_server(server_url: str, api_key: str) -> dict[str, Any]:
    """Probe a llama.cpp / OpenAI-compatible local endpoint."""

    root = _normalize_server_url(server_url)
    if os.environ.get("LAH_DISABLE_NETWORK") == "1":
        return {
            "running": False,
            "health": None,
            "props": {},
            "models": [],
            "model_alias": "",
            "model_path": "",
        }
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    running = False
    health: Any = None
    props: dict[str, Any] = {}
    models: list[str] = []
    errors: list[str] = []
    try:
        status, body = http_request(root + "/health", timeout=1.2, headers=headers)
        if 200 <= status < 300:
            running = True
            try:
                health = json.loads(body.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                health = body.decode("utf-8", errors="replace")[:200]
        else:
            errors.append(f"/health HTTP {status}")
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))
    try:
        status, body = http_request(root + "/props", timeout=1.2, headers=headers)
        if 200 <= status < 300:
            running = True
            parsed = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                props = parsed
        else:
            errors.append(f"/props HTTP {status}")
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))
    if not running:
        try:
            status, body = http_request(root + "/v1/models", timeout=1.2, headers=headers)
            if 200 <= status < 300:
                running = True
                parsed = json.loads(body.decode("utf-8", errors="replace"))
                data = parsed.get("data") if isinstance(parsed, dict) else None
                if isinstance(data, list):
                    models = [str(item.get("id")) for item in data if isinstance(item, dict) and item.get("id")]
        except Exception:  # noqa: BLE001
            pass
    model_alias = str(props.get("model_alias") or "").strip()
    if not model_alias and models:
        model_alias = models[0]
    return {
        "running": running,
        "health": health,
        "props": props,
        "models": models,
        "model_alias": model_alias,
        "model_path": str(props.get("model_path") or ""),
    }


def _backup_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        shutil.copy2(path, backup)
    return str(backup)


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _dump_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _read_json_object(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CodingToolsError(f"{path.name} 不是有效 JSON，未修改原文件：{exc}") from exc
    if not isinstance(data, dict):
        raise CodingToolsError(f"{path.name} 顶层必须是 JSON 对象，未修改原文件")
    return data


def _replace_yaml_block(raw: str, entry_id: str, new_block: str) -> tuple[str, bool]:
    """Replace one top-level ``- id: ...`` block, keeping other blocks/comments intact."""

    lines = raw.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("- id:")]
    for pos, start in enumerate(starts):
        value = lines[start].split(":", 1)[1].strip().strip("\"'")
        if value != entry_id:
            continue
        end = starts[pos + 1] if pos + 1 < len(starts) else len(lines)
        trim = end
        while trim > start + 1 and (not lines[trim - 1].strip() or lines[trim - 1].lstrip().startswith("#")):
            trim -= 1
        merged = lines[:start] + new_block.rstrip("\n").splitlines() + lines[trim:]
        return "\n".join(merged) + ("\n" if raw.endswith("\n") else ""), True
    return raw, False


def _yaml_dump_entry(entry: dict[str, Any]) -> str:
    import yaml

    dumped = yaml.safe_dump([entry], allow_unicode=True, sort_keys=False)
    return str(dumped)


def _toplevel_key_bounds(lines: list[str], key: str) -> tuple[int, int] | None:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    section_start = len(lines)
    for idx, line in enumerate(lines):
        if line.lstrip().startswith("["):
            section_start = idx
            break
    for idx in range(section_start):
        if pattern.match(lines[idx]):
            return idx, section_start
    return None


def _set_toml_root_key(text: str, key: str, value_literal: str) -> str:
    lines = text.splitlines()
    bounds = _toplevel_key_bounds(lines, key)
    if bounds is not None:
        idx, _ = bounds
        lines[idx] = f"{key} = {value_literal}"
        return "\n".join(lines) + ("\n" if text.endswith("\n") or not text else "")
    insert_at = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    lines.insert(insert_at, f"{key} = {value_literal}")
    return "\n".join(lines) + "\n"


def _set_toml_section(text: str, header: str, body: str) -> str:
    lines = text.splitlines()
    start: int | None = None
    end = len(lines)
    for idx, line in enumerate(lines):
        if line.strip() == header:
            start = idx
            for j in range(idx + 1, len(lines)):
                if lines[j].lstrip().startswith("["):
                    end = j
                    break
            break
    block = [header, *body.strip("\n").splitlines()]
    if start is not None:
        merged = lines[:start] + block + ([""] if end < len(lines) else []) + lines[end:]
    else:
        merged = list(lines)
        while merged and not merged[-1].strip():
            merged.pop()
        if merged:
            merged.append("")
        merged.extend(block)
    return "\n".join(merged) + "\n"


def _toml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _bool_from(value: Any) -> bool:
    return bool(value) if isinstance(value, bool) else False


class CodingToolsService:
    def __init__(
        self,
        paths: AppPaths,
        store: ModelStore,
        settings: SettingsService,
        *,
        home: Path | None = None,
    ):
        self.paths = paths
        self.store = store
        self.settings = settings
        self._home = Path(home) if home is not None else Path.home()
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ paths
    @property
    def home(self) -> Path:
        return self._home

    def _cfg(self) -> dict[str, Any]:
        return dict(self.settings.get().get("coding_tools") or {})

    def server_url(self) -> str:
        return _normalize_server_url(str(self._cfg().get("server_url") or ""))

    def openai_base_url(self) -> str:
        return self.server_url() + "/v1"

    def api_key(self) -> str:
        return str(self._cfg().get("api_key") or "sk-local")

    def context_window(self) -> int:
        try:
            return int(self._cfg().get("context_window") or 131072)
        except (TypeError, ValueError):
            return 131072

    def max_tokens(self) -> int:
        try:
            return int(self._cfg().get("max_tokens") or 8192)
        except (TypeError, ValueError):
            return 8192

    def _dsh_profile_config(self) -> Path:
        env_home = os.environ.get("DSH_HOME")
        candidates: list[Path] = []
        if env_home:
            candidates.append(Path(env_home))
        candidates.append(self.home / ".dsh")
        for root in candidates:
            profile = root / "profiles" / "desktop" / "cordis.patch.yml"
            if profile.is_file():
                return profile
            profiles = root / "profiles"
            if profiles.is_dir():
                matches = sorted(profiles.glob("*/cordis.patch.yml"))
                if matches:
                    return matches[0]
        return candidates[-1] / "profiles" / "desktop" / "cordis.patch.yml"

    def _dsh_app(self) -> str | None:
        for candidate in (
            self.home / ".dsh",
            self.home / "deepseek" / "DeepSeek Harness.exe",
            self.home / "DeepSeek Harness" / "DeepSeek Harness.exe",
        ):
            if candidate.is_file():
                return str(candidate)
        for root in _root_candidates():
            for rel in ("deepseek/DeepSeek Harness.exe", "DeepSeek Harness/DeepSeek Harness.exe"):
                candidate = root / rel
                if candidate.is_file():
                    return str(candidate)
        return None

    def _dsh_cli(self) -> str | None:
        return _which("dsh") or _which("dsh.cmd") or _which("dsh.CMD")

    def _claude_dir(self) -> Path:
        return self.home / ".claude"

    def _claude_settings_path(self) -> Path:
        return self._claude_dir() / CLAUDE_SETTINGS_NAME

    def _claude_cli(self) -> str | None:
        return _which("claude") or _which("claude.cmd") or _which("claude.CMD")

    def _codex_config_path(self) -> Path:
        return self.home / ".codex" / "config.toml"

    def _codex_cli(self) -> str | None:
        found = _which("codex") or _which("codex.cmd") or _which("codex.CMD")
        if found:
            return found
        config = self._codex_config_path()
        if config.is_file():
            try:
                text = config.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            match = re.search(r"CODEX_CLI_PATH\s*=\s*['\"]([^'\"]+)['\"]", text)
            if match:
                candidate = Path(match.group(1))
                if candidate.is_file():
                    return str(candidate)
        for root in _root_candidates():
            for rel in ("OpenAI/Codex/codex.exe", "Program Files/OpenAI/Codex/codex.exe"):
                candidate = root / rel
                if candidate.is_file():
                    return str(candidate)
        return None

    def _opencode_config_path(self) -> Path:
        env_path = os.environ.get("OPENCODE_CONFIG")
        if env_path:
            return Path(env_path)
        return self.home / ".config" / "opencode" / "opencode.json"

    def _opencode_cli(self) -> str | None:
        return _which("opencode") or _which("opencode.cmd") or _which("opencode.CMD")

    def _openclaw_config_path(self) -> Path:
        env_path = os.environ.get("OPENCLAW_CONFIG")
        if env_path:
            return Path(env_path)
        return self.home / ".openclaw" / "openclaw.json"

    def _openclaw_cli(self) -> str | None:
        return _which("openclaw") or _which("openclaw.cmd") or _which("openclaw.CMD")

    def _launcher_path(self, tool_id: str) -> Path:
        return self.paths.data_dir / "integrations" / f"start-{tool_id.replace('_', '-')}-local.cmd"

    # ------------------------------------------------------------------ model/server
    def local_text_models(self) -> list[dict[str, Any]]:
        models = self.store.list_models(category="text")
        priority = {"gguf": 0, "ollama": 1, "lmstudio": 2, "huggingface": 3, "local-file": 4}
        items: list[dict[str, Any]] = []
        for model in models:
            runtime = str(model.get("runtime") or "")
            if runtime not in priority:
                continue
            meta = model.get("metadata") or {}
            files = meta.get("files") if isinstance(meta.get("files"), list) else []
            items.append(
                {
                    "uid": model.get("uid"),
                    "name": model.get("name") or model.get("model_id") or model.get("uid"),
                    "runtime": runtime,
                    "path": model.get("install_path") or model.get("path") or "",
                    "files": [str(f) for f in files[:12]],
                    "size_gb": model.get("size_gb"),
                    "runnable": runtime in {"gguf", "lmstudio", "local-file"},
                    "note": "可由 llama.cpp / LM Studio 直接加载" if runtime in {"gguf", "lmstudio"} else "",
                }
            )
        items.sort(key=lambda item: (priority.get(str(item["runtime"]), 9), str(item["name"]).lower()))
        return items

    def server_snapshot(self) -> dict[str, Any]:
        return _probe_openai_server(self.server_url(), self.api_key())

    def _alias_from_claude_configs(self) -> str:
        root = self.server_url()
        settings_dir = self._claude_dir()
        if not settings_dir.is_dir():
            return ""
        for path in sorted(settings_dir.glob("settings*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            env = data.get("env") if isinstance(data, dict) else None
            if not isinstance(env, dict):
                continue
            base = str(env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
            alias = str(env.get("ANTHROPIC_MODEL") or "").strip()
            if alias and base == root:
                return alias
        return ""

    def _alias_from_dsh_config(self) -> str:
        path = self._dsh_profile_config()
        if not path.is_file():
            return ""
        try:
            import yaml

            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return ""
        if not isinstance(doc, list):
            return ""
        root = self.openai_base_url()
        for entry in doc:
            if not isinstance(entry, dict) or entry.get("id") != "llm-pi-ai":
                continue
            providers = (entry.get("config") or {}).get("providers") or {}
            provider = providers.get(DSH_PROVIDER_ID) if isinstance(providers, dict) else None
            if not isinstance(provider, dict):
                continue
            if str(provider.get("baseURL") or "").rstrip("/") != root:
                continue
            models = provider.get("models") or []
            if isinstance(models, list) and models and isinstance(models[0], dict):
                return str(models[0].get("id") or "")
        return ""

    @staticmethod
    def _derive_alias(model: dict[str, Any]) -> str:
        if model.get("runtime") == "ollama":
            runtime_model = str(model.get("model_id") or model.get("name") or "")
            return runtime_model.split(":")[0] if runtime_model else "local-model"
        name = str(model.get("name") or "local-model")
        alias = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._").lower()
        return alias[:48] or "local-model"

    def resolve_model_alias(self, server: dict[str, Any] | None = None) -> str:
        snapshot = server if server is not None else self.server_snapshot()
        if snapshot.get("model_alias"):
            return str(snapshot["model_alias"])
        configured = str(self._cfg().get("model_alias") or "").strip()
        if configured and configured.lower() != "auto":
            return _safe_model_alias(configured)
        for getter in (self._alias_from_claude_configs, self._alias_from_dsh_config):
            alias = getter()
            if alias:
                return alias
        models = self.local_text_models()
        if models:
            return self._derive_alias(models[0])
        return ""

    # ------------------------------------------------------------------ apply / status
    def _dsh_applied(self, alias: str) -> bool:
        path = self._dsh_profile_config()
        if not path.is_file():
            return False
        try:
            import yaml

            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(doc, list):
            return False
        default_ok = False
        provider_ok = False
        root = self.openai_base_url()
        for entry in doc:
            if not isinstance(entry, dict):
                continue
            if entry.get("id") == "agent-default-model":
                cfg = entry.get("config") or {}
                default_ok = cfg.get("provider") == DSH_PROVIDER_ID and cfg.get("model") == alias
            elif entry.get("id") == "llm-pi-ai":
                providers = (entry.get("config") or {}).get("providers") or {}
                provider = providers.get(DSH_PROVIDER_ID) if isinstance(providers, dict) else None
                if isinstance(provider, dict):
                    models = provider.get("models") or []
                    model_ids = {str(m.get("id")) for m in models if isinstance(m, dict)}
                    provider_ok = str(provider.get("baseURL") or "").rstrip("/") == root and alias in model_ids
        return default_ok and provider_ok

    def _claude_applied(self, alias: str) -> bool:
        path = self._claude_settings_path()
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        env = data.get("env") if isinstance(data, dict) else None
        if not isinstance(env, dict):
            return False
        return (
            str(env.get("ANTHROPIC_BASE_URL") or "").rstrip("/") == self.server_url()
            and env.get("ANTHROPIC_MODEL") == alias
            and bool(env.get("ANTHROPIC_AUTH_TOKEN"))
        )

    def _codex_applied(self, alias: str) -> bool:
        path = self._codex_config_path()
        if not path.is_file():
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
        root = text.split("\n[", 1)[0]
        has_model = bool(re.search(rf'(?m)^model\s*=\s*["\']{re.escape(alias)}["\']', root))
        has_provider = bool(re.search(r'(?m)^model_provider\s*=\s*["\']local_ai_hub["\']', root))
        return (
            has_model
            and has_provider
            and self.openai_base_url() in text
            and 'wire_api = "chat"' in text
            and "requires_openai_auth = false" in text
        )

    def _opencode_applied(self, alias: str) -> bool:
        path = self._opencode_config_path()
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        provider = (data.get("provider") or {}).get(PROVIDER_ID) if isinstance(data, dict) else None
        if not isinstance(provider, dict):
            return False
        options = provider.get("options") or {}
        models = provider.get("models") or {}
        return (
            str(options.get("baseURL") or "").rstrip("/") == self.openai_base_url()
            and alias in models
            and data.get("model") == f"{PROVIDER_ID}/{alias}"
        )

    def _openclaw_applied(self, alias: str) -> bool:
        path = self._openclaw_config_path()
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        models = data.get("models") if isinstance(data, dict) else None
        providers = models.get("providers") if isinstance(models, dict) else None
        provider = providers.get(PROVIDER_ID) if isinstance(providers, dict) else None
        primary = (((data.get("agents") or {}).get("defaults") or {}).get("model") or {}).get("primary")
        if not isinstance(provider, dict):
            return False
        ids = {str(m.get("id")) for m in provider.get("models") or [] if isinstance(m, dict)}
        return (
            str(provider.get("baseUrl") or "").rstrip("/") == self.openai_base_url()
            and alias in ids
            and primary == f"{PROVIDER_ID}/{alias}"
        )

    def _launch_command(self, tool_id: str, alias: str) -> tuple[str, Path]:
        script = self._launcher_path(tool_id)
        if tool_id == "dsh":
            app = self._dsh_app()
            cli = self._dsh_cli()
            target = app or cli or "dsh"
            return f'"{target}"' if " " in target else target, script
        if tool_id == "claude_code":
            target = self._claude_cli() or "claude"
            return (
                f'"{target}" --settings "{self._claude_settings_path()}" --model {alias}'
                if " " in target or not target.endswith((".cmd", ".CMD", ".exe"))
                else f"{Path(target).stem} --settings \"{self._claude_settings_path()}\" --model {alias}"
            ), script
        if tool_id == "codex":
            target = self._codex_cli()
            return (f'"{target}"' if target and " " in target else target or "codex"), script
        if tool_id == "opencode":
            target = self._opencode_cli()
            return (f'"{target}"' if target and " " in target else target or "opencode"), script
        if tool_id == "openclaw":
            target = self._openclaw_cli()
            return (f'"{target}"' if target and " " in target else target or "openclaw"), script
        raise CodingToolsError(f"未知编程工具：{tool_id}")

    def _tool_info(self, tool_id: str, alias: str, server: dict[str, Any]) -> dict[str, Any]:
        if tool_id == "dsh":
            config = self._dsh_profile_config()
            cli = self._dsh_cli() or self._dsh_app()
            installed = config.is_file() or bool(self._dsh_cli()) or bool(self._dsh_app())
            applied = self._dsh_applied(alias)
        elif tool_id == "claude_code":
            config = self._claude_settings_path()
            cli = self._claude_cli()
            installed = bool(cli) or self._claude_dir().is_dir()
            applied = self._claude_applied(alias)
        elif tool_id == "codex":
            config = self._codex_config_path()
            cli = self._codex_cli()
            installed = bool(cli) or config.is_file() or config.parent.is_dir()
            applied = self._codex_applied(alias)
        elif tool_id == "openclaw":
            config = self._openclaw_config_path()
            cli = self._openclaw_cli()
            installed = bool(cli) or config.is_file() or config.parent.is_dir()
            applied = self._openclaw_applied(alias)
        elif tool_id == "opencode":
            config = self._opencode_config_path()
            cli = self._opencode_cli()
            installed = bool(cli) or config.is_file() or config.parent.is_dir()
            applied = self._opencode_applied(alias)
        else:
            raise CodingToolsError(f"未知编程工具：{tool_id}")
        launch_command, script = self._launch_command(tool_id, alias)
        return {
            "id": tool_id,
            "name": {
                "dsh": "DSH（DeepSeek Harness）",
                "claude_code": "Claude Code",
                "codex": "Codex",
                "openclaw": "OpenClaw",
                "opencode": "OpenCode",
            }[tool_id],
            "description": TOOL_DESCRIPTIONS[tool_id],
            "installed": installed,
            "applied": applied,
            "protocol": "anthropic-messages" if tool_id == "claude_code" else "openai-chat-completions",
            "needs_proxy": tool_id == "claude_code",
            "config_path": str(config),
            "backup_path": str(config.with_name(config.name + BACKUP_SUFFIX))
            if config.with_name(config.name + BACKUP_SUFFIX).exists()
            else None,
            "cli_path": cli,
            "launch_command": launch_command,
            "launch_script": str(script),
            "launch_script_exists": script.is_file(),
            "install_hint": "" if installed else INSTALL_HINTS[tool_id],
        }

    def overview(self) -> dict[str, Any]:
        server = self.server_snapshot()
        resolved_alias = self.resolve_model_alias(server)
        alias = resolved_alias or "local-model"
        models = self.local_text_models()
        local_api_key = self.api_key()
        server_info = {
            "url": self.server_url(),
            "openai_base_url": self.openai_base_url(),
            "anthropic_base_url": self.server_url(),
            # Never echo the plaintext key: UI shows "set + last 4" and leaves
            # the edit box blank so saving other fields preserves the secret.
            "api_key": "",
            "api_key_set": bool(local_api_key),
            "api_key_hint": mask_secret(local_api_key),
            "api_key_configured": bool(local_api_key),
            "running": bool(server.get("running")),
            "model_alias": alias,
            "model_path": str(server.get("model_path") or ""),
            "models": server.get("models") or [],
            "health": server.get("health"),
        }
        tools = [self._tool_info(tool_id, alias, server) for tool_id in TOOL_IDS]
        return {
            "server": server_info,
            "model": {
                "alias": alias,
                "resolved": bool(resolved_alias),
                "source": "running" if server.get("model_alias") else ("settings" if self._cfg().get("model_alias") else "discovered"),
                "path": self._primary_model_path(server, models),
            },
            "local_text_models": models,
            "tools": tools,
        }

    def _primary_model_path(self, server: dict[str, Any], models: list[dict[str, Any]]) -> str:
        if server.get("model_path"):
            return str(server["model_path"])
        for model in models:
            if model.get("runnable") and model.get("path"):
                return str(model["path"])
        return str(models[0]["path"]) if models and models[0].get("path") else ""

    # ------------------------------------------------------------------ writers
    def _apply_dsh(self, alias: str) -> tuple[Path, str]:
        path = self._dsh_profile_config()
        raw = path.read_text(encoding="utf-8") if path.is_file() else "# DSH profile patch\n"
        openai_url = self.openai_base_url()
        context = self.context_window()
        max_tokens = self.max_tokens()
        name_llm = "@deepseek-ai/dsh-llm-pi-ai"
        name_default = "@deepseek-ai/dsh-agent-default-model"
        existing_llm: dict[str, Any] = {}
        existing_default: dict[str, Any] = {}
        try:
            import yaml

            doc = yaml.safe_load(raw)
            if isinstance(doc, list):
                for entry in doc:
                    if isinstance(entry, dict) and entry.get("id") == "llm-pi-ai":
                        existing_llm = dict(entry)
                    elif isinstance(entry, dict) and entry.get("id") == "agent-default-model":
                        existing_default = dict(entry)
        except Exception:  # noqa: BLE001
            pass
        config = dict(existing_llm.get("config") or {})
        providers = dict(config.get("providers") or {})
        provider = dict(providers.get(DSH_PROVIDER_ID) or {})
        provider["api"] = provider.get("api") or "openai-completions"
        provider["apiKeyEnv"] = provider.get("apiKeyEnv") or "LLAMA_API_KEY"
        provider["baseURL"] = openai_url
        models = [m for m in provider.get("models") or [] if isinstance(m, dict) and m.get("id") != alias]
        models.insert(
            0,
            {
                "id": alias,
                "name": f"{alias} (Local AI Hub)",
                "contextWindow": context,
                "maxTokens": max_tokens,
            },
        )
        provider["models"] = models
        providers[DSH_PROVIDER_ID] = provider
        config["providers"] = providers
        llm_entry = {
            "id": "llm-pi-ai",
            "name": existing_llm.get("name") or name_llm,
            "config": config,
        }
        block = _yaml_dump_entry(llm_entry)
        raw, replaced = _replace_yaml_block(raw, "llm-pi-ai", block)
        if not replaced:
            raw = raw.rstrip("\n") + "\n\n" + block
        default_entry = {
            "id": "agent-default-model",
            "name": existing_default.get("name") or name_default,
            "config": {"provider": DSH_PROVIDER_ID, "model": alias},
        }
        block = _yaml_dump_entry(default_entry)
        raw, replaced = _replace_yaml_block(raw, "agent-default-model", block)
        if not replaced:
            raw = raw.rstrip("\n") + "\n\n" + block
        return path, raw

    def _apply_claude(self, alias: str) -> tuple[Path, str]:
        path = self._claude_settings_path()
        data = _read_json_object(path)
        env = dict(data.get("env") or {}) if isinstance(data.get("env"), dict) else {}
        env.update(
            {
                "ANTHROPIC_BASE_URL": self.server_url(),
                "ANTHROPIC_AUTH_TOKEN": self.api_key(),
                "ANTHROPIC_API_KEY": self.api_key(),
                "ANTHROPIC_MODEL": alias,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": alias,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": alias,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": alias,
                "CLAUDE_CODE_SUBAGENT_MODEL": alias,
                "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(self.context_window()),
                "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(self.max_tokens()),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "CLAUDE_CODE_USE_POWERSHELL_TOOL": "1",
            }
        )
        data["env"] = env
        data.setdefault("requestTimeoutMs", 900000)
        data.setdefault("stream", False)
        data.setdefault("includeCoAuthoredBy", False)
        return path, _dump_json(data)

    def _apply_codex(self, alias: str) -> tuple[Path, str]:
        path = self._codex_config_path()
        raw = path.read_text(encoding="utf-8") if path.is_file() else ""
        raw = _set_toml_root_key(raw, "model", _toml_string(alias))
        raw = _set_toml_root_key(raw, "model_provider", _toml_string("local_ai_hub"))
        raw = _set_toml_root_key(raw, "model_context_window", str(self.context_window()))
        raw = _set_toml_root_key(
            raw,
            "model_auto_compact_token_limit",
            str(max(1024, int(self.context_window() * 0.9))),
        )
        body = "\n".join(
            [
                'name = "Local AI Hub"',
                f"base_url = {_toml_string(self.openai_base_url())}",
                'wire_api = "chat"',
                "requires_openai_auth = false",
                "supports_websockets = false",
            ]
        )
        raw = _set_toml_section(raw, "[model_providers.local_ai_hub]", body)
        return path, raw

    def _apply_opencode(self, alias: str) -> tuple[Path, str]:
        path = self._opencode_config_path()
        data = _read_json_object(path)
        data.setdefault("$schema", "https://opencode.ai/config.json")
        providers = dict(data.get("provider") or {}) if isinstance(data.get("provider"), dict) else {}
        existing = dict(providers.get(PROVIDER_ID) or {}) if isinstance(providers.get(PROVIDER_ID), dict) else {}
        models = dict(existing.get("models") or {}) if isinstance(existing.get("models"), dict) else {}
        models[alias] = {
            "name": f"{alias} (Local AI Hub)",
            "limit": {"context": self.context_window(), "output": self.max_tokens()},
        }
        existing.update(
            {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Local AI Hub",
                "options": {"baseURL": self.openai_base_url(), "apiKey": self.api_key()},
                "models": models,
            }
        )
        providers[PROVIDER_ID] = existing
        data["provider"] = providers
        data["model"] = f"{PROVIDER_ID}/{alias}"
        return path, _dump_json(data)

    def _apply_openclaw(self, alias: str) -> tuple[Path, str]:
        path = self._openclaw_config_path()
        data = _read_json_object(path)
        models_cfg = dict(data.get("models") or {}) if isinstance(data.get("models"), dict) else {}
        if "mode" not in models_cfg:
            models_cfg["mode"] = "merge"
        providers = dict(models_cfg.get("providers") or {}) if isinstance(models_cfg.get("providers"), dict) else {}
        existing = dict(providers.get(PROVIDER_ID) or {}) if isinstance(providers.get(PROVIDER_ID), dict) else {}
        model_entries = [
            dict(m) for m in existing.get("models") or [] if isinstance(m, dict) and m.get("id") != alias
        ]
        model_entries.insert(
            0,
            {
                "id": alias,
                "name": f"{alias} (Local AI Hub)",
                "reasoning": False,
                "input": ["text"],
                "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                "contextWindow": self.context_window(),
                "maxTokens": self.max_tokens(),
            },
        )
        existing.update(
            {
                "baseUrl": self.openai_base_url(),
                "apiKey": self.api_key(),
                "api": "openai-completions",
                "models": model_entries,
            }
        )
        providers[PROVIDER_ID] = existing
        models_cfg["providers"] = providers
        data["models"] = models_cfg
        agents = dict(data.get("agents") or {}) if isinstance(data.get("agents"), dict) else {}
        defaults = dict(agents.get("defaults") or {}) if isinstance(agents.get("defaults"), dict) else {}
        model_cfg = dict(defaults.get("model") or {}) if isinstance(defaults.get("model"), dict) else {}
        model_cfg["primary"] = f"{PROVIDER_ID}/{alias}"
        defaults["model"] = model_cfg
        allow_list = dict(defaults.get("models") or {}) if isinstance(defaults.get("models"), dict) else {}
        allow_list[f"{PROVIDER_ID}/{alias}"] = {"alias": "Local AI Hub"}
        defaults["models"] = allow_list
        agents["defaults"] = defaults
        data["agents"] = agents
        return path, _dump_json(data)

    def _write_launcher(self, tool_id: str, alias: str) -> Path:
        script = self._launcher_path(tool_id)
        server = self.server_url()
        api_key = self.api_key()
        if any(ch in api_key for ch in _UNSAFE_BATCH_CHARS):
            raise CodingToolsError("本地服务 API Key 包含批处理不支持的特殊字符，请在设置中重新生成")

        def _quoted_target(target: str | None, fallback: str) -> str:
            if target:
                if any(ch in target for ch in _UNSAFE_BATCH_CHARS):
                    raise CodingToolsError("启动程序路径包含批处理不支持的特殊字符，请检查本机安装路径")
                return f'"{target}"'
            return fallback

        if tool_id == "dsh":
            target = self._dsh_app() or self._dsh_cli() or "dsh"
            target_arg = _quoted_target(target, "dsh")
            launch = f'start "" {target_arg}' if Path(target).is_file() else f"call {target_arg}"
            lines = [
                "@echo off",
                "chcp 65001 >nul",
                f'set "LLAMA_API_KEY={api_key}"',
                launch,
            ]
        elif tool_id == "claude_code":
            lines = [
                "@echo off",
                "chcp 65001 >nul",
                f'claude --settings "{self._claude_settings_path()}" --model "{alias}" %*',
            ]
        elif tool_id == "codex":
            target = self._codex_cli()
            lines = ["@echo off", "chcp 65001 >nul", f'{_quoted_target(target, "codex")} %*']
        elif tool_id == "opencode":
            target = self._opencode_cli()
            lines = ["@echo off", "chcp 65001 >nul", f'{_quoted_target(target, "opencode")} %*']
        else:
            target = self._openclaw_cli()
            lines = ["@echo off", "chcp 65001 >nul", f'{_quoted_target(target, "openclaw")} %*']
        lines.append(f"rem Local AI Hub endpoint: {server} (model: {alias})")
        _write_text(script, "\r\n".join(lines) + "\r\n")
        return script

    def apply(self, tool_id: str, model_alias: str | None = None) -> dict[str, Any]:
        if tool_id == "all":
            return self.apply_all(model_alias=model_alias)
        if tool_id not in TOOL_IDS:
            raise CodingToolsError(f"未知编程工具：{tool_id}（支持：{', '.join(TOOL_IDS)}）")
        with self._lock:
            server = self.server_snapshot()
            alias = (model_alias or "").strip() or self.resolve_model_alias(server)
            if not alias:
                raise CodingToolsError("未检测到本地文本模型，请先扫描本机模型或启动本地模型服务")
            alias = _safe_model_alias(alias)
            if tool_id == "dsh":
                config_path, content = self._apply_dsh(alias)
            elif tool_id == "claude_code":
                config_path, content = self._apply_claude(alias)
            elif tool_id == "codex":
                config_path, content = self._apply_codex(alias)
            elif tool_id == "openclaw":
                config_path, content = self._apply_openclaw(alias)
            else:
                config_path, content = self._apply_opencode(alias)
            backup = _backup_file(config_path)
            _write_text(config_path, content)
            script = self._write_launcher(tool_id, alias)
            info = self._tool_info(tool_id, alias, server)
            info.update(
                {
                    "applied": True,
                    "backup_path": backup,
                    "launch_script": str(script),
                    "launch_script_exists": script.is_file(),
                    "message": f"已将本地模型 {alias} 接入 {info['name']}，配置已写入 {config_path}",
                }
            )
            return info

    def apply_all(self, model_alias: str | None = None) -> dict[str, Any]:
        """One-click: connect every detected/installed coding tool."""

        with self._lock:
            server = self.server_snapshot()
            alias = (model_alias or "").strip() or self.resolve_model_alias(server)
            if not alias:
                raise CodingToolsError("未检测到本地文本模型，请先扫描本机模型或启动本地模型服务")
            alias = _safe_model_alias(alias)
            applied: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []
            for tool_id in TOOL_IDS:
                info = self._tool_info(tool_id, alias, server)
                if not info["installed"]:
                    skipped.append({"id": tool_id, "name": info["name"], "reason": "未安装"})
                    continue
                applied.append(self.apply(tool_id, model_alias=alias))
            return {
                "tool_id": "all",
                "model_alias": alias,
                "applied": [{"id": item["id"], "name": item["name"], "config_path": item["config_path"]} for item in applied],
                "skipped": skipped,
                "message": f"已一键接入 {len(applied)} 个已安装工具，跳过 {len(skipped)} 个未安装工具",
            }