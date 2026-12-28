"""AI summaries for community news (local first, optional external OpenAI-compatible API).

All network calls happen only after an explicit user click.  The API key is never
returned by :meth:`CommunityAIService.public_config` and is masked in logs / UI;
it is stored only in the dedicated ``community_ai.json`` file (not in community
source exports).  Summaries are cached by a content hash so repeat clicks do not
re-bill the user.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import socket
import subprocess
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.winproc import hidden_subprocess_kwargs

logger = logging.getLogger(__name__)

DEFAULT_AI_CONFIG: dict[str, Any] = {
    "mode": "auto",  # auto | local | external | off
    "external_enabled": False,
    "external_base_url": "",
    "external_model": "",
    "external_api_key": "",
    "local_base_url": "",
    "local_model": "",
    "timeout_seconds": 30,
}
LOCAL_PROBES: tuple[tuple[str, str, str], ...] = (
    ("Ollama", "http://127.0.0.1:11434/v1", "http://127.0.0.1:11434/api/tags"),
    ("LM Studio", "http://127.0.0.1:1234/v1", "http://127.0.0.1:1234/v1/models"),
    ("llama.cpp", "http://127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1/models"),
    ("vLLM", "http://127.0.0.1:8000/v1", "http://127.0.0.1:8000/v1/models"),
)
PROMPT_SYSTEM = (
    "你是一个简洁的中文 AI 新闻讲解员。请用克制、好懂的中文解释这条 AI 社区新闻，"
    "严格分成三点，每点一小段（总共不超过 180 字）：\n"
    "1. 讲了什么\n2. 为什么值得看\n3. 你能用它做什么\n不要编造原文没有的事实。"
)


class SummaryError(RuntimeError):
    """User-facing AI summary failure."""


class SummaryCancelled(SummaryError):
    """The user stopped generation."""


def mask_secret(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "*" * len(raw)
    return f"{raw[:3]}{'*' * max(4, len(raw) - 6)}{raw[-3:]}"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _offline() -> bool:
    return os.environ.get("LAH_DISABLE_NETWORK", "").strip().lower() in {"1", "true", "yes", "on"}


def _host_is_internal(host: str) -> bool:
    """Return True for localhost names / loopback / private / link-local IP literals."""

    if not host:
        return True
    lowered = host.lower()
    if lowered in {"localhost", "localhost.localdomain"}:
        return True
    if lowered.endswith((".localhost", ".local", ".internal", ".lan")):
        return True

    def _is_internal_ip(ip: ipaddress._BaseAddress) -> bool:
        mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
        target = mapped if mapped is not None else ip
        return bool(
            target.is_loopback
            or target.is_private
            or target.is_link_local
            or target.is_reserved
            or target.is_multicast
            or target.is_unspecified
        )

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return _is_internal_ip(ip)
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError):
        return False
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            resolved = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if _is_internal_ip(resolved):
            return True
    return False


def _validate_url(url: str, *, external: bool) -> str:
    """Validate a configured endpoint.

    External endpoints must use https and must not point at loopback/内网;
    local endpoints may be plain http on loopback/private addresses.
    """

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise SummaryError("服务地址需要以 http:// 或 https:// 开头")
    host = parsed.hostname or ""
    if not host:
        raise SummaryError("服务地址缺少主机名")
    if parsed.username or parsed.password:
        raise SummaryError("服务地址不应包含用户名或密码")
    if external:
        if parsed.scheme != "https":
            raise SummaryError("外部服务请使用 https://；明文 http 会让 API Key 在网络上暴露。")
        if _host_is_internal(host):
            raise SummaryError("外部服务地址不能指向本机回环或内网；本机模型请填「本地模型」一栏。")
    return url


def _validate_terminal_url(resp: Any, *, allow_local: bool) -> None:
    """Check the final URL after redirects (the opener follows redirects by default)."""

    geturl = getattr(resp, "geturl", None)
    if geturl is None:
        return
    final = urllib.parse.urlparse(str(geturl()))
    if final.scheme not in {"http", "https"}:
        raise SummaryError("AI 服务跳转后的地址不合法（仅支持 http/https）。")
    host = final.hostname or ""
    if not allow_local and _host_is_internal(host):
        raise SummaryError("AI 服务被重定向到本机回环或内网地址，已拦截。")


def content_hash(item: dict[str, Any]) -> str:
    blob = "\n".join(
        [
            str(item.get("source_id") or "").strip(),
            str(item.get("url") or "").strip(),
            str(item.get("title") or "").strip(),
            str(item.get("summary") or "").strip(),
        ]
    )
    return hashlib.sha256(blob.encode("utf-8", errors="replace")).hexdigest()


def _is_windows() -> bool:
    """Platform check isolated so tests do not mutate global ``os.name``."""

    return os.name == "nt"


def _restrict_file_acl(path: Path) -> None:
    """Best-effort owner-only permissions for files that may hold an API key.

    On Windows this removes inherited ACEs and grants only the current user;
    on POSIX it tightens the mode to 0600. Failures are logged but never block
    saving the user's configuration.
    """

    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    if not _is_windows():
        return
    user = str(os.environ.get("USERNAME") or "").strip()
    if not user:
        return
    try:
        completed = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
            capture_output=True,
            text=True,
            timeout=10,
            **hidden_subprocess_kwargs(),
            check=False,
        )
        if completed.returncode != 0:
            logger.warning("收紧 %s ACL 失败（退出码 %s）", path.name, completed.returncode)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("收紧 %s ACL 异常：%s", path.name, exc)


class CommunityAIService:
    """Resolve local/external chat model, stream summaries and cache results."""

    def __init__(self, container: Any, *, opener: Callable[..., Any] | None = None) -> None:
        self.c = container
        self.paths = container.paths
        # The lifecycle container already resolves ``data_dir`` to
        # ``<core>/lifecycle``; config and cache live side by side there.
        self.config_file: Path = Path(self.paths.data_dir) / "community_ai.json"
        self.cache_file: Path = Path(self.paths.data_dir) / "community_ai_cache.json"
        # v0.19.0 wrote the config one level too deep (``lifecycle/lifecycle/``).
        self._legacy_config_file: Path = Path(self.paths.data_dir) / "lifecycle" / "community_ai.json"
        self._opener = opener or urllib.request.urlopen
        self._lock = threading.RLock()
        self._migrate_legacy_config()
        self._cleanup_legacy_backups()

    def _cleanup_legacy_backups(self) -> None:
        """Remove old migrated ``*.bak`` copies so stale API keys do not linger."""

        legacy_dir = self._legacy_config_file.parent
        if not legacy_dir.is_dir():
            return
        for backup in legacy_dir.glob("community_ai.json*.bak"):
            with contextlib.suppress(OSError):
                backup.unlink()
                logger.info("removed stale community AI legacy backup: %s", backup.name)

    def _migrate_legacy_config(self) -> None:
        """One-time read migration of the old nested ``lifecycle/lifecycle`` config.

        The legacy file is copied to the canonical location (with owner-only
        ACL) and then deleted; old ``*.bak`` copies are cleaned so no plaintext
        API key remains in the nested directory.
        """

        legacy = self._legacy_config_file
        if not legacy.exists() or self.config_file.exists():
            return
        data = self._read(legacy)
        if not data:
            return
        with contextlib.suppress(OSError):
            self._write(self.config_file, data)
            legacy.unlink()
            logger.info("community AI config migrated from legacy nested dir; legacy file removed")

    # ------------------------------------------------------------------ config
    def _read(self, path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        _restrict_file_acl(tmp)
        tmp.replace(path)
        _restrict_file_acl(path)

    def config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_AI_CONFIG)
        stored = self._read(self.config_file)
        for key in cfg:
            if key in stored and stored[key] is not None:
                cfg[key] = stored[key]
        cfg["mode"] = str(cfg.get("mode") or "auto").lower()
        if cfg["mode"] not in {"auto", "local", "external", "off"}:
            cfg["mode"] = "auto"
        cfg["external_enabled"] = bool(cfg.get("external_enabled"))
        with contextlib.suppress(TypeError, ValueError):
            cfg["timeout_seconds"] = max(5, min(120, int(cfg.get("timeout_seconds") or 30)))
        return cfg

    def save_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config()
        allowed = set(DEFAULT_AI_CONFIG) | {"clear_api_key"}
        unknown = set(patch) - allowed
        if unknown:
            raise SummaryError("未知设置项：" + ", ".join(sorted(unknown)))
        for key, value in patch.items():
            if key == "clear_api_key":
                if value:
                    cfg["external_api_key"] = ""
                continue
            if key == "timeout_seconds":
                try:
                    value = max(5, min(120, int(value)))
                except (TypeError, ValueError):
                    raise SummaryError("超时时间需要是 5–120 秒之间的整数") from None
            if key == "mode" and str(value) not in {"auto", "local", "external", "off"}:
                raise SummaryError("来源只能是自动、仅本地、仅外部或关闭")
            if key in {"external_base_url", "local_base_url"}:
                value = str(value or "").strip().rstrip("/")
                if value:
                    _validate_url(value, external=(key == "external_base_url"))
            elif key in {"external_model", "local_model"}:
                value = str(value or "").strip()[:120]
            elif key == "external_api_key":
                value = str(value or "").strip()
            elif key == "external_enabled":
                value = bool(value)
            cfg[key] = value
        self._write(self.config_file, cfg)
        # Log only a redacted, key-free snapshot.
        safe = self.public_config(cfg)
        logger.info("community AI config updated: %s", {k: v for k, v in safe.items() if k != "external_api_key"})
        return safe

    def public_config(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = cfg or self.config()
        public = {k: v for k, v in cfg.items() if k != "external_api_key"}
        public["has_api_key"] = bool(str(cfg.get("external_api_key") or "").strip())
        public["external_api_key_masked"] = mask_secret(cfg.get("external_api_key"))
        return public

    # ------------------------------------------------------------------ local
    def _get_json(self, url: str, timeout: float = 1.2, headers: dict[str, str] | None = None) -> Any:
        req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
        with self._opener(req, timeout=timeout) as resp:  # type: ignore[union-attr]
            raw = resp.read()
        return json.loads(raw.decode("utf-8", errors="replace") or "{}")

    def discover_local(self) -> dict[str, Any] | None:
        """Find a local text model: explicit config → workbench → Online endpoints → Ollama/common ports."""

        cfg = self.config()
        base = str(cfg.get("local_base_url") or "").strip()
        model = str(cfg.get("local_model") or "").strip()
        if base:
            if not model:
                try:
                    data = self._get_json(base.rstrip("/") + "/models", timeout=1.5)
                    ids = [str(m.get("id") or "") for m in (data.get("data") or []) if isinstance(m, dict)]
                    model = ids[0] if ids else ""
                except Exception:  # noqa: BLE001
                    model = ""
            if model:
                return {"provider": "local", "base_url": base, "model": model, "label": f"本地模型 · {model}"}
        # Running workbench chat model (reuse existing local model settings).
        try:
            wb = getattr(self.c, "workbench", None)
            for entry in wb.list_models() if wb is not None else []:
                if entry.get("workbench_type") != "chat":
                    continue
                if entry.get("status") == "running" or entry.get("endpoint"):
                    endpoint = str(entry.get("endpoint") or "http://127.0.0.1:11434").rstrip("/")
                    if not endpoint.endswith("/v1"):
                        endpoint += "/v1"
                    name = str(entry.get("runtime_model") or entry.get("model_id") or "local-model")
                    return {"provider": "local", "base_url": endpoint, "model": name, "label": f"本机模型 · {name}"}
        except Exception:  # noqa: BLE001
            pass
        # Saved external-model endpoints (OpenAI compatible / local), enabled + online.
        try:
            from local_ai_hub.lifecycle.services.endpoints import EndpointService

            for entry in EndpointService(self.paths).list_endpoints():
                if not entry.get("enabled", True):
                    continue
                if entry.get("status") != "online" and not (entry.get("last_probe") or {}).get("ok"):
                    continue
                endpoint = str(entry.get("base_url") or entry.get("endpoint") or "").strip()
                model = str(entry.get("model") or entry.get("default_model") or "")
                if endpoint and model:
                    return {
                        "provider": "local",
                        "base_url": endpoint,
                        "model": model,
                        "label": str(entry.get("name") or model),
                    }
        except Exception:  # noqa: BLE001
            pass
        if _offline():
            return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(LOCAL_PROBES)) as pool:
            futures = {pool.submit(self._probe_one, *spec): spec for spec in LOCAL_PROBES}
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                if result is not None:
                    return result
        return None

    def _probe_one(self, label: str, base_url: str, probe: str) -> dict[str, Any] | None:
        try:
            data = self._get_json(probe, timeout=0.9)
        except Exception:  # noqa: BLE001 - per-probe isolation
            return None
        models: list[str] = []
        if isinstance(data, dict):
            for item in data.get("models") or data.get("data") or []:
                if isinstance(item, dict):
                    mid = str(item.get("model") or item.get("id") or item.get("name") or "")
                    if mid:
                        models.append(mid)
        if models:
            return {"provider": "local", "base_url": base_url, "model": models[0], "label": f"{label} · {models[0]}"}
        return None

    def resolve_backend(self) -> dict[str, Any] | None:
        cfg = self.config()
        mode = str(cfg.get("mode") or "auto")
        if mode == "off":
            return None
        local_backend = None if mode == "external" else self.discover_local()
        if local_backend:
            return local_backend
        if mode in {"auto", "external"} and cfg.get("external_enabled"):
            base = str(cfg.get("external_base_url") or "").strip()
            model = str(cfg.get("external_model") or "").strip()
            if base and model:
                return {
                    "provider": "external",
                    "base_url": base,
                    "model": model,
                    "api_key": str(cfg.get("external_api_key") or ""),
                    "label": f"外部模型 · {model}",
                }
        return None

    # ------------------------------------------------------------------ cache
    def _cache_key(self, item: dict[str, Any], backend: dict[str, Any]) -> str:
        source_id = str(item.get("source_id") or "").strip()
        return f"{content_hash(item)}:{source_id}:{backend.get('provider')}:{backend.get('model')}"

    def clear_cache(self) -> dict[str, Any]:
        with self._lock, contextlib.suppress(OSError):
            if self.cache_file.exists():
                self.cache_file.unlink()
        return {"cleared": True}

    def cache_size(self) -> int:
        data = self._read(self.cache_file)
        return len(data.get("entries") or {}) if isinstance(data.get("entries"), dict) else 0

    # --------------------------------------------------------------- generate
    def summarize(
        self,
        item: dict[str, Any],
        *,
        on_chunk: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        backend = self.resolve_backend()
        if backend is None:
            cfg = self.config()
            if cfg.get("mode") == "off":
                raise SummaryError("AI 讲讲已关闭；可以在「AI 讲讲设置」里重新开启。")
            raise SummaryError("还没配置能讲新闻的 AI 模型。可以先点「去设置」选一个本地或外部模型，不影响继续看新闻。")
        key = self._cache_key(item, backend)
        if not force:
            cached = self._read(self.cache_file)
            entries = cached.get("entries") if isinstance(cached.get("entries"), dict) else {}
            hit = entries.get(key)
            if isinstance(hit, dict) and hit.get("text"):
                if on_chunk:
                    on_chunk(str(hit["text"]))
                return {
                    "ok": True,
                    "text": str(hit["text"]),
                    "cached": True,
                    "provider": backend["provider"],
                    "model": backend["model"],
                    "label": backend.get("label") or backend["model"],
                }
        title = str(item.get("title") or "").strip()
        summary = str(item.get("summary") or "").strip()
        url = str(item.get("url") or "").strip()
        user_prompt = (
            f"新闻标题：{title}\n摘要：{summary or '（无摘要，只能根据标题解释，请勿编造）'}\n链接：{url}\n\n"
            "请按「讲了什么 / 为什么值得看 / 你能用它做什么」三点简洁解释。"
        )
        messages = [{"role": "system", "content": PROMPT_SYSTEM}, {"role": "user", "content": user_prompt}]
        cfg = self.config()
        timeout = float(cfg.get("timeout_seconds") or 30)
        text = self._chat_stream(backend, messages, timeout=timeout, on_chunk=on_chunk, cancel_event=cancel_event)
        text = text.strip()
        if not text:
            raise SummaryError("模型没有返回内容，请稍后再试，或先打开原文看看。")
        if on_chunk is None or not (cancel_event and cancel_event.is_set()):
            self._save_cache(key, item, backend, text)
        return {
            "ok": True,
            "text": text,
            "cached": False,
            "provider": backend["provider"],
            "model": backend["model"],
            "label": backend.get("label") or backend["model"],
        }

    def _save_cache(self, key: str, item: dict[str, Any], backend: dict[str, Any], text: str) -> None:
        with self._lock:
            data = self._read(self.cache_file)
            entries = data.get("entries") if isinstance(data.get("entries"), dict) else {}
            entries[key] = {
                "text": text,
                "title": str(item.get("title") or "")[:200],
                "url": str(item.get("url") or ""),
                "source_id": str(item.get("source_id") or ""),
                "provider": backend.get("provider"),
                "model": backend.get("model"),
                "created_at": _now_iso(),
            }
            data = {"version": 1, "entries": entries}
            with contextlib.suppress(OSError):
                self._write(self.cache_file, data)

    def _chat_stream(
        self,
        backend: dict[str, Any],
        messages: list[dict[str, str]],
        *,
        timeout: float,
        on_chunk: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> str:
        base = str(backend.get("base_url") or "").rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        url = base + "/chat/completions"
        payload = {
            "model": backend.get("model") or "",
            "messages": messages,
            "temperature": 0.3,
            "max_tokens": 420,
            "stream": bool(on_chunk),
        }
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
        if backend.get("api_key"):
            headers["Authorization"] = f"Bearer {backend['api_key']}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            resp = self._opener(req, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - network error includes URLError / HTTPError
            detail = getattr(exc, "reason", None) or exc
            raise SummaryError(f"连不上 AI 模型服务（{detail}）；请检查服务是否启动、地址和网络是否正常。") from exc
        try:
            allow_local = backend.get("provider") != "external"
            _validate_terminal_url(resp, allow_local=allow_local)
            ctype = str(resp.headers.get("Content-Type") or "").lower() if getattr(resp, "headers", None) else ""
            if "text/event-stream" in ctype or payload["stream"]:
                return self._read_stream(resp, on_chunk=on_chunk, cancel_event=cancel_event)
            raw = self._read_non_stream(resp, cancel_event=cancel_event)
            return self._parse_response(raw)
        except SummaryCancelled:
            raise
        except SummaryError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SummaryError(f"AI 讲讲没有成功：{exc}；可以先打开原文浏览。") from exc
        finally:
            with contextlib.suppress(Exception):
                resp.close()

    def _read_stream(
        self,
        resp: Any,
        *,
        on_chunk: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> str:
        parts: list[str] = []
        for raw_line in resp:
            if cancel_event is not None and cancel_event.is_set():
                raise SummaryCancelled("已停止生成")
            line = (
                raw_line.decode("utf-8", errors="replace").strip()
                if isinstance(raw_line, bytes)
                else str(raw_line).strip()
            )
            if not line:
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            choices = event.get("choices") if isinstance(event, dict) else None
            if not isinstance(choices, list) or not choices:
                continue
            delta = (choices[0].get("delta") or {}).get("content") if isinstance(choices[0], dict) else None
            if delta:
                parts.append(str(delta))
                if on_chunk:
                    on_chunk(str(delta))
        return "".join(parts)

    def _read_non_stream(self, resp: Any, *, cancel_event: threading.Event | None) -> str:
        """Read a non-streaming body in chunks, honouring the cancel event between chunks."""

        chunks: list[bytes] = []
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SummaryCancelled("已停止生成")
            part = resp.read(4096)
            if not part:
                break
            chunks.append(part)
        return b"".join(chunks).decode("utf-8", errors="replace")

    @staticmethod
    def _parse_response(raw: str) -> str:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise SummaryError("AI 服务返回的内容看不懂，请检查模型名或稍后再试。") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise SummaryError("AI 服务没有返回可用的讲解内容，请检查模型名后重试。") from exc
        return str(content or "")


def item_privacy_note() -> str:
    return "会把你正在看的这条新闻的标题、摘要和链接发送到所选 AI 服务；不会发送本机文件或隐私信息。"
