"""Real provider adapters for AI comic-drama stages.

Every adapter exposes ``execute(request: dict) -> dict`` matching the stage
provider protocol.  All network / subprocess calls go through small module-level
helper functions so tests can monkeypatch them offline; failures are wrapped in
:class:`~local_ai_hub.drama.providers.ProviderError` with a Chinese message.

Adapters currently shipped:

* :class:`OpenAICompatibleTextProvider` — OpenAI-compatible ``/v1/chat/completions`` (llm).
* :class:`ComfyUIWorkflowProvider` — submit a ComfyUI API workflow, poll history,
  download images / videos / audio (image / whitebox / video / voice / upscale).
* :class:`OpenAITTSProvider` — OpenAI-compatible ``/audio/speech`` TTS (voice).
* :class:`FFmpegComposeProvider` — concat real shot videos into a final mp4 (compose).
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeAlias

from ..winproc import hidden_subprocess_kwargs
from . import h3_tela, routing, workflow_graph
from .providers import ProviderError

DEFAULT_COMFY_TIMEOUT = 240.0
DEFAULT_HTTP_TIMEOUT = 30.0
TTS_TIMEOUT = 60.0
FFMPEG_TIMEOUT = 300.0

Headers: TypeAlias = dict[str, str] | None

# --------------------------------------------------------------------------- HTTP seams
# Tests monkeypatch these module-level functions; production calls urllib directly.


def _assert_http_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ProviderError("仅支持 http/https 服务地址")


class _StrictRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect hop: non-http(s) targets are rejected."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: Any,
        msg: Any,
        headers: Any,
        newurl: Any,
    ) -> Any:
        _assert_http_url(str(newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _http_open(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: Headers = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> bytes:
    _assert_http_url(url)
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(_StrictRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read()
    except ProviderError:
        raise
    except urllib.error.URLError as exc:
        raise ProviderError(f"网络请求失败：{exc}") from exc


def http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: Headers = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    raw = _http_open(url, method="POST", body=body, headers=hdrs)
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ProviderError(f"服务端返回了无法解析的 JSON：{exc}") from exc
    return parsed if isinstance(parsed, dict) else {"data": parsed}


def http_get_json(url: str, *, headers: Headers = None, timeout: float = DEFAULT_HTTP_TIMEOUT) -> dict[str, Any]:
    raw = _http_open(url, headers=headers, timeout=timeout)
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ProviderError(f"服务端返回了无法解析的 JSON：{exc}") from exc
    return parsed if isinstance(parsed, dict) else {"data": parsed}


def http_get_bytes(url: str, *, headers: Headers = None, timeout: float = DEFAULT_HTTP_TIMEOUT) -> bytes:
    return _http_open(url, headers=headers, timeout=timeout)


def http_post_bytes(
    url: str,
    payload: dict[str, Any],
    *,
    headers: Headers = None,
    timeout: float = TTS_TIMEOUT,
) -> bytes:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    return _http_open(url, method="POST", body=body, headers=hdrs)


def http_post_multipart(
    url: str,
    *,
    files: dict[str, tuple[str, bytes, str]],
    fields: dict[str, str] | None = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> dict[str, Any]:
    boundary = f"lah-drama-{os.urandom(8).hex()}"
    lines: list[bytes] = []
    for name, value in (fields or {}).items():
        lines.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, (filename, data, content_type) in files.items():
        lines.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode()
        )
        lines.append(data)
        lines.append(b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode())
    body = b"".join(lines)
    hdrs = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    raw = _http_open(url, method="POST", body=body, headers=hdrs)
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return {"uploaded": True}
    return parsed if isinstance(parsed, dict) else {"data": parsed}


# ------------------------------------------------------------------ workflow fill
def _fill_template(node: Any, mapping: dict[str, Any]) -> Any:
    """Deep-copy a workflow JSON template, replacing ``{{key}}`` placeholders."""

    if isinstance(node, dict):
        return {key: _fill_template(value, mapping) for key, value in node.items()}
    if isinstance(node, list):
        return [_fill_template(value, mapping) for value in node]
    if isinstance(node, str):
        exact = re.fullmatch(r"\{\{([a-z0-9_]+)\}\}", node)
        if exact is not None and exact.group(1) in mapping:
            # Preserve numeric/bool types for INT/FLOAT inputs (width, seed).
            return mapping[exact.group(1)]
        value = node
        for key, replacement in mapping.items():
            value = value.replace("{{" + key + "}}", str(replacement))
        return value
    return json.loads(json.dumps(node))


def _as_list(value: Any, fallback: list[Any]) -> list[Any]:
    return list(value) if isinstance(value, list | tuple) and len(value) == 2 else list(fallback)


# --------------------------------------------------------------------- adapters
class OpenAICompatibleTextProvider:
    """Calls an OpenAI-compatible chat endpoint to produce a JSON storyboard."""

    kind = "llm"

    def __init__(
        self,
        registry: Any,
        record: dict[str, Any],
        *,
        chat_fn: Callable[..., Any] | None = None,
        cloud: bool = False,
    ) -> None:
        self._registry = registry
        self._record = dict(record)
        self._chat_fn = chat_fn
        self._cloud = cloud
        self._api_key: str | None = None

    @property
    def provider_id(self) -> str:
        prefix = "cloud-llm" if self._cloud else "llm"
        return f"{prefix}:{self._record.get('id') or 'endpoint'}"

    # ----------------------------------------------------------------- protocol
    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        if request.get("task") != "storyboard":
            raise ProviderError("文本模型仅支持分镜（storyboard）任务")
        self._load_secret()
        base_url = str(self._record.get("base_url") or "").rstrip("/")
        project = request.get("project") or {}
        settings = project.get("settings") or {}
        model = self._record.get("model") or (self._record.get("models") or [None])[0]
        if not model:
            model = (settings.get("llm") or {}).get("model") or ""
        if not base_url:
            raise ProviderError("未配置文本模型端点地址")
        messages = [
            {
                "role": "system",
                "content": "你是短剧分镜编剧。只输出 JSON 对象，不要解释、不要 Markdown 代码围栏；"
                "结构为 episodes → scenes → shots，每个镜头写清画面、动作、对白与心理活动。",
            },
            {"role": "user", "content": str(request.get("prompt") or "")},
        ]
        chat = self._chat_fn or self._default_chat
        try:
            response = chat(base_url, str(model), messages, timeout=180.0)
        except Exception as exc:  # noqa: BLE001 - transport/protocol errors wrapped below
            raise ProviderError(f"文本模型调用失败：{exc}") from exc
        content = str(response.get("content") or "")
        storyboard = self._parse_storyboard(content)
        return {
            "status": "done",
            "simulated": False,
            "provider": self.provider_id,
            "storyboard": storyboard,
            "data": {"usage": response.get("usage") or {}},
        }

    # ----------------------------------------------------------------- helpers
    def _resolve_paths(self) -> Any:
        service = getattr(self._registry, "service", self._registry)
        container = getattr(service, "container", None)
        return (
            getattr(container, "paths", None) or getattr(service, "paths", None) or getattr(service, "data_dir", None)
        )

    def _load_secret(self) -> None:
        """Read the endpoint key via the sealed endpoint record (never logged/returned)."""

        record = self._record
        secret = str(record.get("api_key") or record.get("secret") or "")
        endpoint_id = record.get("id")
        if not secret and endpoint_id:
            paths = self._resolve_paths()
            if paths is not None:
                with contextlib.suppress(Exception):
                    from local_ai_hub.lifecycle.services.endpoints import EndpointService

                    detail = EndpointService(paths).get_endpoint(str(endpoint_id), reveal_secret=True)
                    secret = str(detail.get("api_key") or detail.get("secret") or "")
                    record.setdefault("base_url", detail.get("base_url"))
                    record.setdefault("model", detail.get("model") or (detail.get("models") or [None])[0])
        self._api_key = secret or None

    def _default_chat(
        self,
        endpoint: str,
        model: str,
        messages: list[dict[str, str]],
        *,
        timeout: float,
    ) -> dict[str, Any]:
        key = self._api_key
        if not key:
            from local_ai_hub.lifecycle.services import workbench as workbench_service

            return workbench_service.openai_chat(endpoint, model, messages, timeout=timeout)
        base = str(endpoint or "").rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 1024,
            "stream": False,
        }
        raw = http_post_json(
            base + "/chat/completions",
            payload,
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
        )
        choices = raw.get("choices") or []
        first = choices[0] if choices else None
        raw_message = first.get("message") if isinstance(first, dict) else None
        message: dict[str, Any] = raw_message if isinstance(raw_message, dict) else {}
        content = message.get("content") or message.get("reasoning_content") or ""
        return {"content": str(content), "usage": raw.get("usage") or {}, "raw": raw}

    @staticmethod
    def _parse_storyboard(text: str) -> dict[str, Any]:
        if not text or not text.strip():
            raise ProviderError("文本模型返回为空")
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`")
            newline = cleaned.find("\n")
            cleaned = cleaned[newline + 1 :] if newline >= 0 else cleaned
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ProviderError("分镜响应中没有 JSON 对象")
        try:
            obj = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ProviderError(f"分镜响应不是合法 JSON：{exc}") from exc
        if not isinstance(obj, dict):
            raise ProviderError("分镜响应必须是 JSON 对象")
        episodes = obj.get("episodes")
        if not isinstance(episodes, list) or not episodes:
            raise ProviderError("分镜缺少非空 episodes 列表")
        for episode in episodes:
            if not isinstance(episode, dict):
                raise ProviderError("剧集条目格式错误")
            scenes = episode.get("scenes")
            if not isinstance(scenes, list) or not scenes:
                raise ProviderError("剧集缺少 scenes 列表")
            for scene in scenes:
                if not isinstance(scene, dict):
                    raise ProviderError("场次条目格式错误")
                shots = scene.get("shots")
                if not isinstance(shots, list) or not shots:
                    raise ProviderError("场次缺少 shots 列表")
        return obj


class OpenAITTSProvider:
    """OpenAI-compatible ``/audio/speech`` TTS adapter for voice lines."""

    kind = "voice"

    def __init__(
        self,
        registry: Any,
        config: dict[str, Any],
        *,
        post_bytes: Callable[..., bytes] | None = None,
        cloud: bool = False,
    ) -> None:
        self._registry = registry
        self._service = getattr(registry, "service", registry)
        self._cfg = dict(config)
        self._post_bytes = post_bytes or http_post_bytes
        self._cloud = cloud
        self._api_key: str | None = None

    @property
    def provider_id(self) -> str:
        if self._cloud:
            return f"cloud-tts:{self._cfg.get('id') or self._cfg.get('name') or 'openai'}"
        return f"tts:{self._cfg.get('name') or 'openai'}"

    def _resolve_paths(self) -> Any:
        service = getattr(self._registry, "service", self._registry)
        container = getattr(service, "container", None)
        return (
            getattr(container, "paths", None) or getattr(service, "paths", None) or getattr(service, "data_dir", None)
        )

    def _load_secret(self) -> None:
        """Read the endpoint key via the sealed endpoint record (never logged/returned)."""

        record = self._cfg
        secret = str(record.get("api_key") or record.get("secret") or "")
        endpoint_id = record.get("id")
        if not secret and endpoint_id:
            paths = self._resolve_paths()
            if paths is not None:
                with contextlib.suppress(Exception):
                    from local_ai_hub.lifecycle.services.endpoints import EndpointService

                    detail = EndpointService(paths).get_endpoint(str(endpoint_id), reveal_secret=True)
                    secret = str(detail.get("api_key") or detail.get("secret") or "")
                    record.setdefault("base_url", detail.get("base_url"))
                    record.setdefault("model", detail.get("model") or (detail.get("models") or [None])[0])
        self._api_key = secret or None

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        lines = request.get("lines") or []
        if not lines:
            return {
                "status": "skipped",
                "artifact": None,
                "simulated": False,
                "provider": self.provider_id,
                "note": "无对白行",
            }
        self._load_secret()
        base = str(self._cfg.get("base_url") or "").rstrip("/")
        if not base:
            raise ProviderError("TTS 适配器未配置 base_url")
        if not base.endswith("/v1"):
            base += "/v1"
        model = self._cfg.get("model") or request.get("model") or ""
        default_voice = self._cfg.get("voice") or ""
        fmt = self._cfg.get("response_format") or "mp3"
        ext_map = {"mp3": "mp3", "wav": "wav", "opus": "opus", "aac": "m4a"}
        mime_map = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/opus", "aac": "audio/mp4"}
        ext = ext_map.get(fmt, "mp3")
        mime = mime_map.get(fmt, "audio/mpeg")
        shot = request.get("shot") or {}
        shot_id = str(shot.get("id") or request.get("project_id") or "shot")
        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        files: list[dict[str, Any]] = []
        for index, line in enumerate(lines, start=1):
            text = str(line.get("text") or "").strip()
            if not text:
                continue
            voice = default_voice or line.get("voice_id") or line.get("speaker") or "default"
            body: dict[str, Any] = {"model": model, "input": text, "voice": voice, "response_format": fmt}
            try:
                raw = self._post_bytes(base + "/audio/speech", body, headers=headers, timeout=TTS_TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                raise ProviderError(f"TTS 合成失败：{exc}") from exc
            rel = f"assets/shots/{shot_id}/voice_{index}.{ext}"
            path = self._service.store.write_asset(request["project_id"], rel, raw)
            files.append({"path": path, "mime": mime, "voice": voice, "text": text})

        if not files:
            return {
                "status": "skipped",
                "artifact": None,
                "simulated": False,
                "provider": self.provider_id,
                "note": "没有可合成的语音行",
            }
        first = files[0]
        artifact = {
            "kind": "audio",
            "path": first["path"],
            "mime": first["mime"],
            "simulated": False,
            "provider": self.provider_id,
        }
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": self.provider_id,
            "data": {"files": files, "lines": lines},
        }


class OpenAIImageProvider:
    """OpenAI-compatible ``/images/generations`` image adapter (cloud image stage)."""

    kind = "image"

    def __init__(
        self,
        registry: Any,
        record: dict[str, Any],
        *,
        post_json: Callable[..., dict[str, Any]] | None = None,
        get_bytes: Callable[..., bytes] | None = None,
    ) -> None:
        self._registry = registry
        self._service = getattr(registry, "service", registry)
        self._record = dict(record)
        self._post = post_json or http_post_json
        self._get_bytes = get_bytes or http_get_bytes
        self._api_key: str | None = None

    @property
    def provider_id(self) -> str:
        return f"cloud-image:{self._record.get('id') or 'endpoint'}"

    # ----------------------------------------------------------------- secret
    def _resolve_paths(self) -> Any:
        service = getattr(self._registry, "service", self._registry)
        container = getattr(service, "container", None)
        return (
            getattr(container, "paths", None) or getattr(service, "paths", None) or getattr(service, "data_dir", None)
        )

    def _load_secret(self) -> None:
        """Read the endpoint key via the sealed endpoint record (never logged/returned)."""

        record = self._record
        secret = str(record.get("api_key") or record.get("secret") or "")
        endpoint_id = record.get("id")
        if not secret and endpoint_id:
            paths = self._resolve_paths()
            if paths is not None:
                with contextlib.suppress(Exception):
                    from local_ai_hub.lifecycle.services.endpoints import EndpointService

                    detail = EndpointService(paths).get_endpoint(str(endpoint_id), reveal_secret=True)
                    secret = str(detail.get("api_key") or detail.get("secret") or "")
                    record.setdefault("base_url", detail.get("base_url"))
                    record.setdefault("model", detail.get("model") or (detail.get("models") or [None])[0])
        self._api_key = secret or None

    # ----------------------------------------------------------------- protocol
    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        self._load_secret()
        base = str(self._record.get("base_url") or "").rstrip("/")
        if not base:
            raise ProviderError("云端图像端点未配置服务地址")
        if not base.endswith("/v1"):
            base += "/v1"
        model = str(self._record.get("model") or request.get("model") or "").strip()
        if not model:
            raise ProviderError("云端图像模型未指定模型名")
        prompt = str(request.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("缺少画面提示词，无法生成图像")
        width = int(request.get("width") or 960)
        height = int(request.get("height") or 540)
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "size": f"{width}x{height}",
            "n": 1,
            "response_format": "b64_json",
        }
        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            raw = self._post(base + "/images/generations", payload, headers=headers, timeout=DEFAULT_HTTP_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - transport/protocol errors wrapped below
            raise ProviderError(f"云端图像模型调用失败：{exc.__class__.__name__}") from exc

        items = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(items, list) or not items:
            raise ProviderError("图像服务未返回可用图片")
        image_bytes, mime = self._extract_image(items[0])
        if not image_bytes:
            raise ProviderError("图像服务返回的内容无法解析")

        project_id = str(request.get("project_id") or "")
        shot = request.get("shot") or {}
        shot_id = str(shot.get("id") or "shot")
        rel = str(request.get("artifact_rel") or "").strip()
        if not rel:
            rel = f"assets/shots/{shot_id}/image.png"
        rel = self._rel_with_mime(rel, mime)
        path = self._service.store.write_asset(project_id, rel, image_bytes)
        artifact = {
            "kind": "image",
            "path": path,
            "mime": mime,
            "simulated": False,
            "provider": self.provider_id,
        }
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": self.provider_id,
            "data": {"files": [artifact], "model": model},
        }

    # ----------------------------------------------------------------- helpers
    def _extract_image(self, item: Any) -> tuple[bytes, str]:
        if not isinstance(item, dict):
            return b"", ""
        b64 = str(item.get("b64_json") or "").strip()
        if b64:
            if b64.startswith("data:"):
                b64 = b64.split(",", 1)[-1]
            try:
                image_bytes = base64.b64decode(b64)
            except (ValueError, TypeError) as exc:
                raise ProviderError(f"图片 base64 内容无法解码：{exc.__class__.__name__}") from exc
            return image_bytes, _image_mime_from_bytes(image_bytes)
        url = str(item.get("url") or "").strip()
        if url:
            if not routing.is_public_url(url):
                raise ProviderError("图像服务返回的下载地址不是公网 http(s) 地址")
            headers: dict[str, str] = {}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            try:
                image_bytes = self._get_bytes(url, headers=headers, timeout=DEFAULT_HTTP_TIMEOUT)
            except Exception as exc:  # noqa: BLE001
                raise ProviderError(f"下载生成图片失败：{exc.__class__.__name__}") from exc
            return image_bytes, _image_mime_from_url(url)
        return b"", ""

    @staticmethod
    def _rel_with_mime(rel: str, mime: str) -> str:
        suffix = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "image/webp": ".webp",
        }.get(mime, ".png")
        if re.search(r"\.(png|jpe?g|webp)$", rel, re.IGNORECASE):
            rel = re.sub(r"\.(png|jpe?g|webp)$", suffix, rel, flags=re.IGNORECASE)
        elif not rel.endswith(suffix):
            rel = rel + suffix
        return rel


def _image_mime_from_bytes(image: bytes) -> str:
    if image[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if image[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if image[:4] == b"RIFF" and image[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _image_mime_from_url(url: str) -> str:
    lowered = url.lower().split("?", 1)[0]
    if lowered.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lowered.endswith(".webp"):
        return "image/webp"
    return "image/png"


class TelaH3Provider:
    """MiniMax H3 NVFP4 real video provider via tela 0.6.1 (fail-closed)."""

    kind = "video"
    name = "tela-h3-nvfp4"
    label = "tela 0.6.1 · MiniMax H3 NVFP4"

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self._service = getattr(registry, "service", registry)

    @property
    def provider_id(self) -> str:
        return "tela:h3-nvfp4"

    def _comfy_root(self) -> str:
        try:
            registry = self._registry
            getter = getattr(registry, "_comfy_status", None)
            if callable(getter):
                status = getter()
                return str(status.get("root") or "") if isinstance(status, dict) else ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    def info(self) -> dict[str, Any]:
        probe = h3_tela.probe_tela_recipe(self._comfy_root() or None)
        recipe = probe.get("recipe") or h3_tela.H3_RECIPE
        if not probe.get("available"):
            return {
                "available": False,
                "provider": self.provider_id,
                "provider_label": self.label,
                "simulated": True,
                "detail": (
                    "未找到 tela 0.6.1 或 MiniMax H3 NVFP4 必要组件："
                    + "；".join(probe.get("missing") or [])
                    + "。已按失败关闭处理，不会回退 Wan/LTX 或把缩放 PNG 当作视频。"
                ),
                "hint": (
                    "安装 tela 0.6.1 并把 minimax-h3-ref2va-nvfp4.safetensors 放入 "
                    "ComfyUI/models/diffusion_models，设置 COMFYUI_MODELS 或安装到默认目录。"
                ),
                "recipe": recipe,
            }
        return {
            "available": True,
            "provider": self.provider_id,
            "provider_label": self.label,
            "simulated": False,
            "detail": (
                "tela 0.6.1 + MiniMax H3 NVFP4 就绪：960x544 / 107 帧 / 4 步 / CFG 1.0，"
                "turbo LoRA :1:branch，--vram-budget 8gb --spark on"
                "（本机 8GB+32GB 实测 67.4s/83.8s，写盘 0.00GB，spill 0MB）。"
            ),
            "hint": "",
            "recipe": recipe,
        }

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        probe = h3_tela.probe_tela_recipe(self._comfy_root() or None)
        if not probe.get("available"):
            raise ProviderError(
                "tela H3 NVFP4 不可用：" + "；".join(probe.get("missing") or []) + "。不会回退到 Wan/LTX 或缩放 PNG。"
            )
        store = self._service.store
        project_id = str(request.get("project_id") or "")
        shot = request.get("shot") or {}
        shot_id = str(shot.get("id") or "shot")
        image_ref = str(request.get("image") or "")
        if not image_ref:
            raise ProviderError("缺少镜头关键帧，无法用 tela H3 生成视频（失败关闭，不回退占位 PNG）")
        keyframe_state = ((shot.get("stages") or {}).get("keyframe") or {}).get("artifact") or {}
        if isinstance(keyframe_state, dict) and (
            keyframe_state.get("simulated") or str(keyframe_state.get("kind") or "") == "svg"
        ):
            raise ProviderError("镜头关键帧仍是占位 SVG，不是真实首帧；tela H3 拒绝用占位图充当视频输入")
        ref_local = store.resolve_asset(project_id, image_ref)
        if not ref_local.is_file() or ref_local.suffix.lower() == ".svg":
            raise ProviderError("镜头关键帧文件不存在或不是真实图片；tela H3 已失败关闭")
        prompt = str(request.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("视频提示词为空，tela H3 无法渲染")
        prompt_rel = f"assets/shots/{shot_id}/tela_prompt.txt"
        store.write_asset(project_id, prompt_rel, prompt)
        prompt_path = store.resolve_asset(project_id, prompt_rel)
        rel = f"assets/shots/{shot_id}/video_h3_nvfp4.mp4"
        output_path = store.resolve_asset(project_id, rel)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            seed = int(request.get("seed") or 20261216)
        except (TypeError, ValueError):
            seed = 20261216
        try:
            result = h3_tela.run_tela_render(
                tela_exe=probe["exe"],
                checkpoint=probe["checkpoint"],
                models_dir=probe["models_dir"],
                ref_image=ref_local,
                prompt_text=prompt,
                prompt_path=prompt_path,
                output_path=output_path,
                seed=seed,
            )
        except h3_tela.TelaUnavailableError as exc:
            raise ProviderError(str(exc)) from exc
        # run_tela_render validated the temp render and atomically replaced output_path;
        # do not re-read/re-write the whole video or delete an old asset beforehand.
        artifact = {
            "kind": "video",
            "path": rel,
            "mime": "video/mp4",
            "simulated": False,
            "provider": self.provider_id,
            "meta": {"recipe": result.get("recipe"), "seconds": result.get("seconds"), "size": result.get("size")},
        }
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": self.provider_id,
            "data": {"seconds": result.get("seconds"), "size": result.get("size"), "recipe": result.get("recipe")},
            "note": f"tela 0.6.1 H3 NVFP4 真实出片 {result.get('seconds')}s",
        }


class ComfyUIWorkflowProvider:
    """Submit a ComfyUI API workflow, poll history and download produced files."""

    kind = "image"

    def __init__(
        self,
        registry: Any,
        pack: dict[str, Any],
        *,
        kind: str | None = None,
        post_json: Callable[..., dict[str, Any]] | None = None,
        get_json: Callable[..., dict[str, Any]] | None = None,
        get_bytes: Callable[..., bytes] | None = None,
        upload: Callable[..., dict[str, Any]] | None = None,
        timeout: float | None = None,
        endpoint: str | None = None,
    ) -> None:
        self._registry = registry
        self._service = getattr(registry, "service", registry)
        self._pack = dict(pack)
        self._endpoint = endpoint
        self._kind = kind or str(self._pack.get("stage") or "keyframe")
        self._post = post_json or http_post_json
        self._get = get_json or http_get_json
        self._bytes = get_bytes or http_get_bytes
        self._upload = upload or http_post_multipart
        self._timeout = float(timeout or os.environ.get("LAH_DRAMA_COMFY_TIMEOUT") or DEFAULT_COMFY_TIMEOUT)
        self._poll = float(os.environ.get("LAH_DRAMA_COMFY_POLL") or 1.0)

    @property
    def provider_id(self) -> str:
        return f"comfyui:{self._pack.get('id') or 'pack'}"

    # ----------------------------------------------------------------- protocol
    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        root, models_dir = self._comfy_root()
        graph, report = workflow_graph.resolve_pack_graph(self._pack, root, models_dir=models_dir)
        if not graph:
            raise ProviderError("；".join(report.get("errors") or ["工作流未绑定可执行的 API 工作流"]))
        endpoint = self._comfy_endpoint()
        if not endpoint:
            raise ProviderError("未检测到运行中的 ComfyUI 服务")
        mapping = self._mapping(request)
        self._fill_model_placeholders(graph)
        filled = _fill_template(graph, mapping)
        image_ref = mapping.get("image")
        if image_ref:
            uploaded = self._upload_image(endpoint, request, str(image_ref))
            if uploaded:
                mapping["image"] = uploaded
                filled = _fill_template(graph, mapping)
        try:
            submitted = self._post(endpoint.rstrip("/") + "/prompt", {"prompt": filled}, timeout=DEFAULT_HTTP_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"提交 ComfyUI 工作流失败：{exc}") from exc
        prompt_id = str(submitted.get("prompt_id") or "")
        if not prompt_id:
            node_errors = submitted.get("node_errors") or submitted.get("error") or submitted
            raise ProviderError(f"ComfyUI 拒绝了工作流：{json.dumps(node_errors, ensure_ascii=False)[:400]}")
        outputs = self._wait_history(endpoint, prompt_id)
        files = self._download_outputs(endpoint, outputs, request)
        if not files:
            raise ProviderError("ComfyUI 未产出可用文件")
        first = files[0]
        manifest_simulated = bool(self._pack.get("simulated"))
        if self._kind in {"video", "upscale"} and str(first.get("kind")) != "video":
            # A scaled PNG / SaveImage output is NOT a real video/upscale product.
            raise ProviderError(
                f"ComfyUI 工作流仅产出 {first.get('kind')} 文件，未产出真实视频/超分结果；"
                "已按失败关闭处理，不会把 PNG 当作视频。"
            )
        artifact = {
            "kind": first["kind"],
            "path": first["path"],
            "mime": first["mime"],
            "simulated": manifest_simulated,
            "provider": self.provider_id,
        }
        return {
            "status": "preview" if manifest_simulated else "done",
            "artifact": artifact,
            "simulated": manifest_simulated,
            "provider": self.provider_id,
            "note": "白模/示意占位流程（simulated=true），非真实成片" if manifest_simulated else "",
            "data": {
                "files": files,
                "prompt_id": prompt_id,
                "meta": first.get("meta", {}),
                "dry_run": report,
            },
        }

    def _fill_model_placeholders(self, graph: dict[str, Any]) -> None:
        """Replace ``__CHECKPOINT__`` only when a real checkpoint file exists."""

        status = self._comfy_status()
        raw = status.get("checkpoint_models")
        checkpoints = [str(x) for x in raw if str(x).strip()] if isinstance(raw, list) else []
        if not checkpoints:
            return
        for node in graph.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for key, value in inputs.items():
                if isinstance(value, str) and value == "__CHECKPOINT__":
                    inputs[key] = checkpoints[0]

    # ----------------------------------------------------------------- mapping
    def _mapping(self, request: dict[str, Any]) -> dict[str, Any]:
        shot = request.get("shot") or {}
        whitebox_raw = shot.get("whitebox")
        whitebox: dict[str, Any] = whitebox_raw if isinstance(whitebox_raw, dict) else {}
        project = request.get("project") or {}
        style = project.get("style") or {}
        resolution = _as_list(style.get("resolution"), [960, 540])
        target = _as_list(request.get("to"), [1920, 1080])
        return {
            "prompt": str(request.get("prompt") or ""),
            "negative_prompt": str(request.get("negative_prompt") or ""),
            "width": request.get("width") or resolution[0],
            "height": request.get("height") or resolution[1],
            "seed": request.get("seed") or 0,
            "image": request.get("image"),
            "frames": request.get("frames") or whitebox.get("frames") or 0,
            "fps": request.get("fps") or 24,
            "target_width": target[0],
            "target_height": target[1],
        }

    def _comfy_status(self) -> dict[str, Any]:
        workbench = getattr(self._service, "container", None)
        workbench = getattr(workbench, "workbench", None) if workbench is not None else None
        if workbench is None:
            return {}
        try:
            return dict(workbench.comfyui_status())
        except Exception:  # noqa: BLE001
            return {}

    def _comfy_root(self) -> tuple[Path | None, Path | None]:
        status = self._comfy_status()
        root = Path(str(status.get("root") or "")) if status.get("root") else None
        models_dir = root / "models" if root else None
        return root, models_dir

    def _comfy_endpoint(self) -> str:
        if self._endpoint:
            return self._endpoint
        status = self._comfy_status()
        return str(status.get("url") or status.get("endpoint") or "")

    # ----------------------------------------------------------------- history
    def _wait_history(self, endpoint: str, prompt_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self._timeout
        url = endpoint.rstrip("/") + f"/history/{prompt_id}"
        while time.monotonic() < deadline:
            history: dict[str, Any] = {}
            try:
                history = self._get(url, timeout=10.0)
            except Exception:  # noqa: BLE001
                history = {}
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if isinstance(entry, dict):
                outputs = entry.get("outputs")
                if isinstance(outputs, dict) and outputs:
                    return outputs
            time.sleep(self._poll)
        raise ProviderError("等待 ComfyUI 产出超时")

    def _download_outputs(
        self,
        endpoint: str,
        outputs: dict[str, Any],
        request: dict[str, Any],
    ) -> list[dict[str, Any]]:
        store = self._service.store
        project_id = str(request.get("project_id") or "")
        shot_id = str((request.get("shot") or {}).get("id") or "shot")
        buckets = (
            ("images", "image", "image/png"),
            ("gifs", "video", "image/gif"),
            ("videos", "video", "video/mp4"),
            ("audio", "audio", "audio/mpeg"),
        )
        files: list[dict[str, Any]] = []
        for node_out in outputs.values():
            if not isinstance(node_out, dict):
                continue
            for bucket, kind, mime in buckets:
                for item in node_out.get(bucket) or []:
                    if not isinstance(item, dict):
                        continue
                    filename = str(item.get("filename") or "")
                    if not filename:
                        continue
                    subfolder = str(item.get("subfolder") or "")
                    file_type = str(item.get("type") or "output")
                    query = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": file_type})
                    try:
                        raw = self._bytes(endpoint.rstrip("/") + f"/view?{query}", timeout=120.0)
                    except Exception as exc:  # noqa: BLE001
                        raise ProviderError(f"下载 ComfyUI 输出失败：{filename}：{exc}") from exc
                    ext = Path(filename).suffix.lstrip(".") or "bin"
                    rel = f"assets/shots/{shot_id}/{kind}_{len(files) + 1}.{ext}"
                    path = store.write_asset(project_id, rel, raw)
                    files.append(
                        {"kind": kind, "path": path, "mime": mime, "meta": {"filename": filename, "bucket": bucket}}
                    )
        return files

    def _upload_image(self, endpoint: str, request: dict[str, Any], image_ref: str) -> str | None:
        store = self._service.store
        project_id = str(request.get("project_id") or "")
        try:
            local = store.resolve_asset(project_id, image_ref)
            if not local.is_file():
                return None
            uploaded = self._upload(
                endpoint.rstrip("/") + "/upload/image",
                files={"image": (local.name, local.read_bytes(), "image/png")},
                timeout=DEFAULT_HTTP_TIMEOUT,
            )
            if not isinstance(uploaded, dict):
                return None
            return str(uploaded.get("name") or uploaded.get("filename") or "") or None
        except Exception:  # noqa: BLE001 - reference upload is best-effort
            return None


def _resolve_ffmpeg_exe() -> str | None:
    """Lazy shared-toolchain ffmpeg lookup (PATH + packaged imageio fallback)."""
    from local_ai_hub.lifecycle.core.toolchain import find_ffmpeg

    return find_ffmpeg()


def _validate_compose_output(video_path: Path) -> dict[str, Any]:
    """Validate the fresh compose temp output before it may replace an old film."""
    from .h3_tela import validate_video_playable

    return validate_video_playable(video_path)


class FFmpegComposeProvider:
    """Concat finished real shot videos into a final mp4 via ffmpeg."""

    kind = "compose"

    def __init__(self, registry: Any, *, runner: Callable[..., None] | None = None) -> None:
        self._registry = registry
        self._service = getattr(registry, "service", registry)
        self._runner = runner

    @property
    def provider_id(self) -> str:
        return "ffmpeg"

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        project = request.get("project")
        if not isinstance(project, dict):
            raise ProviderError("合成阶段缺少项目数据")
        store = self._service.store
        clips: list[Path] = []
        for _episode, _scene, shot in self._iter_shots(project):
            artifact = ((shot.get("stages") or {}).get("video") or {}).get("artifact") or {}
            if not isinstance(artifact, dict) or artifact.get("simulated") or not artifact.get("path"):
                return self._preview("尚缺真实镜头视频，仅生成成片清单预览")
            local = store.resolve_asset(project["id"], str(artifact["path"]))
            if not local.is_file():
                return self._preview("存在缺失的镜头视频文件，仅生成成片清单预览")
            clips.append(local)
        if not clips:
            return self._preview("没有可合成的镜头视频，仅生成成片清单预览")

        out_rel = f"exports/{project['id']}_final.mp4"
        out_path = store.resolve_asset(project["id"], out_rel)
        try:
            self._concat(clips, out_path)
        except Exception as exc:  # noqa: BLE001
            raise ProviderError(f"ffmpeg 合成失败：{exc}") from exc
        rel = store.write_asset(project["id"], out_rel, out_path.read_bytes())
        artifact = {"kind": "video", "path": rel, "mime": "video/mp4", "simulated": False, "provider": self.provider_id}
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": self.provider_id,
            "data": {"clips": len(clips)},
        }

    @staticmethod
    def _iter_shots(project: dict[str, Any]) -> Any:
        from . import models

        yield from models.iter_shots(project)

    def _concat(self, clips: list[Path], out_path: Path) -> None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".{out_path.stem}.", suffix=".tmp", dir=str(out_path.parent)))
        tmp_out = tmp_dir / out_path.name
        try:
            if self._runner is not None:
                self._runner(clips, tmp_out)
            else:
                ffmpeg_exe = _resolve_ffmpeg_exe()
                if not ffmpeg_exe:
                    raise ProviderError(
                        "未检测到 FFmpeg（PATH 与内置回退均不可用），无法合成成片；请安装 FFmpeg 后重试"
                    )
                list_path = tmp_dir / "concat.txt"
                with list_path.open("w", encoding="utf-8") as fh:
                    for clip in clips:
                        fh.write(f"file '{clip.as_posix()}'\n")
                concat_cmd = [
                    ffmpeg_exe,
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-c",
                    "copy",
                    str(tmp_out),
                ]
                try:
                    subprocess.run(
                        concat_cmd,
                        stdin=subprocess.DEVNULL,
                        check=True,
                        capture_output=True,
                        timeout=FFMPEG_TIMEOUT,
                        **hidden_subprocess_kwargs(),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise RuntimeError("ffmpeg 合成超时，原成片保持不变") from exc
            if not tmp_out.is_file() or tmp_out.stat().st_size <= 0:
                raise RuntimeError("ffmpeg 未生成合成视频，原成片保持不变")
            try:
                _validate_compose_output(tmp_out)
            except Exception as exc:  # noqa: BLE001 - any validation failure keeps the old film
                raise RuntimeError(f"合成视频校验失败，原成片保持不变：{exc}") from exc
            os.replace(tmp_out, out_path)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @staticmethod
    def _preview(note: str) -> dict[str, Any]:
        return {"status": "preview", "artifact": None, "simulated": True, "provider": "ffmpeg", "note": note}


__all__ = [
    "ComfyUIWorkflowProvider",
    "FFmpegComposeProvider",
    "OpenAICompatibleTextProvider",
    "OpenAIImageProvider",
    "OpenAITTSProvider",
    "http_get_bytes",
    "http_get_json",
    "http_post_bytes",
    "http_post_json",
    "http_post_multipart",
]
