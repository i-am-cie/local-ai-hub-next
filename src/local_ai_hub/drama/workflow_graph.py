"""ComfyUI workflow graph helpers for the drama pipeline.

The drama pipeline can consume ComfyUI workflows in two shapes:

* **API graph** (``{node_id: {"class_type": ..., "inputs": ...}}``) — the shape
  submitted to ``POST /prompt``.  This is what built-in packs embed inline.
* **UI format** (``nodes`` / ``links`` / ``definitions``, as saved by the
  ComfyUI editor) — the on-disk shape of the machine's user workflows,
  custom-node examples and blueprints.  A best-effort UI→API converter covers
  plain core nodes; subgraph / blueprint wrapped nodes are reported as a
  boundary instead of being silently miscompiled.

Every public function returns a report dict with ``valid`` / ``errors`` /
``warnings`` / ``boundary`` so the caller can surface dry-run results instead
of pretending an unbound workflow is executable.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Core ComfyUI node class types recognised for dry-run validation.
# Unknown nodes are not fatal (they may come from installed custom nodes), but
# they are listed in the report so the UI can flag them.
KNOWN_CORE_NODES: frozenset[str] = frozenset(
    {
        "CheckpointLoaderSimple",
        "CheckpointLoader",
        "LoraLoader",
        "LoraLoaderModelOnly",
        "VAELoader",
        "UNETLoader",
        "ModelSamplingAuraFlow",
        "CLIPLoader",
        "DualCLIPLoader",
        "CLIPTextEncode",
        "CLIPSetLastLayer",
        "EmptyLatentImage",
        "EmptySD3LatentImage",
        "EmptyImage",
        "KSampler",
        "KSamplerAdvanced",
        "VAEDecode",
        "VAEEncode",
        "SaveImage",
        "PreviewImage",
        "LoadImage",
        "ImageScale",
        "ImageScaleBy",
        "ImageScaleToTotalPixels",
        "UpscaleModelLoader",
        "ImageUpscaleWithModel",
        "LatentUpscale",
        "LatentUpscaleBy",
        "ControlNetLoader",
        "ControlNetApply",
        "StyleModelLoader",
        "StyleModelApply",
        "ConditioningCombine",
        "ConditioningConcat",
        "ConditioningZeroOut",
        "ConditioningSetArea",
        "Note",
        "Reroute",
        "PrimitiveNode",
        "INTConstant",
        "FLOATConstant",
        "StringConstant",
        "ImageBatch",
        "ImageBlend",
        "RepeatImageBatch",
        "GetImageSize",
    }
)

# Input keys that carry a model file name (checked against models/ on disk).
MODEL_INPUT_KEYS: frozenset[str] = frozenset(
    {
        "ckpt_name",
        "unet_name",
        "vae_name",
        "clip_name",
        "clip_name1",
        "clip_name2",
        "lora_name",
        "upscale_model",
        "style_model",
        "t2i_model",
        "control_net_name",
        "checkpoint",
    }
)

_PLACEHOLDER_RE = re.compile(r"^__[A-Z0-9_]+__$")
_TEMPLATE_RE = re.compile(r"^\{\{[a-z0-9_]+\}\}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def detect_format(payload: Any) -> str:
    """Return ``"api"``, ``"ui"`` or ``"unknown"`` for a parsed workflow."""

    if not isinstance(payload, dict):
        return "unknown"
    if "nodes" in payload or "links" in payload:
        return "ui"
    for value in payload.values():
        if isinstance(value, dict) and "class_type" in value:
            return "api"
    return "unknown"


def _iter_api_nodes(graph: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [(str(k), v) for k, v in graph.items() if isinstance(v, dict)]


def _model_references(graph: dict[str, Any]) -> dict[str, str]:
    refs: dict[str, str] = {}
    for node_id, node in _iter_api_nodes(graph):
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if key in MODEL_INPUT_KEYS and isinstance(value, str) and value.strip():
                refs[f"{node_id}.{key}"] = value
    return refs


def _find_model_file(models_dir: Path, name: str) -> bool:
    """Best-effort match of a model file name under the ComfyUI ``models`` dir."""

    if not models_dir.is_dir():
        return False
    target = Path(name).name.lower()
    return any(path.is_file() and path.name.lower() == target for path in models_dir.rglob("*"))


def validate_api_graph(graph: Any, *, models_dir: Path | None = None) -> dict[str, Any]:
    """Dry-run validation of an API graph.

    Reports structural errors, unknown node types, unresolved model files and
    template placeholders.  A graph is ``valid`` when it has a non-empty
    structural shape; missing models / unknown nodes only downgrade to
    warnings because they depend on the installed ComfyUI environment.
    """

    errors: list[str] = []
    warnings: list[str] = []
    unknown_nodes: list[str] = []
    missing_models: list[str] = []
    placeholders: list[str] = []
    template_tokens: list[str] = []

    if not isinstance(graph, dict) or not graph:
        errors.append("工作流图为空或不是 API 格式对象")
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "unknown_nodes": unknown_nodes,
            "missing_models": missing_models,
            "placeholders": placeholders,
            "template_tokens": template_tokens,
            "boundary": "",
        }

    nodes = _iter_api_nodes(graph)
    if not nodes:
        errors.append("API 图中没有带 class_type 的节点")

    for node_id, node in nodes:
        class_type = str(node.get("class_type") or "")
        if not class_type:
            errors.append(f"节点 {node_id} 缺少 class_type")
            continue
        if class_type not in KNOWN_CORE_NODES:
            unknown_nodes.append(f"{node_id}:{class_type}")
        inputs = node.get("inputs")
        if "inputs" in node and inputs is None:
            errors.append(f"节点 {node_id}（{class_type}）的 inputs 为空")
        elif inputs is not None and not isinstance(inputs, dict):
            errors.append(f"节点 {node_id}（{class_type}）的 inputs 不是对象")

    for ref, name in _model_references(graph).items():
        if _PLACEHOLDER_RE.match(name):
            placeholders.append(f"{ref}={name}")
            continue
        if _TEMPLATE_RE.match(name):
            # ``{{prompt}}`` / ``{{width}}`` are runtime template variables filled
            # by the adapter before submission; they are not unresolved sentinels.
            template_tokens.append(f"{ref}={name}")
            continue
        if models_dir is not None and not _find_model_file(models_dir, name):
            missing_models.append(f"{ref}={name}")

    # Collect unresolved sentinels and runtime template tokens from scalar inputs.
    for node_id, node in nodes:
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if not isinstance(value, str):
                continue
            if _PLACEHOLDER_RE.match(value):
                placeholders.append(f"{node_id}.{key}={value}")
            elif _TEMPLATE_RE.match(value):
                template_tokens.append(f"{node_id}.{key}={value}")

    if unknown_nodes:
        preview = ", ".join(unknown_nodes[:5])
        warnings.append(f"包含 {len(unknown_nodes)} 个非内置节点类型，需对应自定义节点已安装：{preview}")
    if missing_models:
        warnings.append(f"在 models 目录未找到 {len(missing_models)} 个模型文件：{', '.join(missing_models[:5])}")
    if placeholders:
        warnings.append(f"仍有 {len(placeholders)} 个待填充占位符：{', '.join(placeholders[:5])}")
    if template_tokens:
        warnings.append(f"包含 {len(template_tokens)} 个运行时模板变量（执行前由适配器填充）")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "unknown_nodes": unknown_nodes,
        "missing_models": missing_models,
        "placeholders": placeholders,
        "template_tokens": template_tokens,
        "boundary": "",
    }


def _widget_value(entry: dict[str, Any], node: dict[str, Any]) -> Any:
    """Resolve a widget value for a UI node input entry."""

    named = node.get("widgets_values_named")
    if isinstance(named, dict) and entry.get("name") in named:
        return named[entry["name"]]
    widget = entry.get("widget")
    if isinstance(widget, dict) and widget.get("name") and isinstance(named, dict):
        return named.get(widget["name"])
    values = node.get("widgets_values")
    if isinstance(values, list):
        inputs = node.get("inputs") or []
        match = next(
            (i for i, e in enumerate(inputs) if isinstance(e, dict) and e.get("name") == entry.get("name")),
            None,
        )
        if match is not None and match < len(values):
            return values[match]
    return None


def _normalize_ui_links(raw: Any) -> dict[int, list[Any]]:
    """Normalise ComfyUI link entries (list or dict form) into a dict by id."""

    links: dict[int, list[Any]] = {}
    if isinstance(raw, list):
        for link in raw:
            if isinstance(link, list) and len(link) >= 5:
                try:
                    links[int(link[0])] = link
                except (TypeError, ValueError):
                    continue
            elif isinstance(link, dict) and "id" in link:
                try:
                    links[int(link["id"])] = [
                        int(link["id"]),
                        link.get("origin_id"),
                        link.get("origin_slot"),
                        link.get("target_id"),
                        link.get("target_slot"),
                        link.get("type", ""),
                    ]
                except (TypeError, ValueError):
                    continue
    elif isinstance(raw, dict):
        for link in raw.values():
            if isinstance(link, dict) and "id" in link:
                try:
                    links[int(link["id"])] = [
                        int(link["id"]),
                        link.get("origin_id"),
                        link.get("origin_slot"),
                        link.get("target_id"),
                        link.get("target_slot"),
                        link.get("type", ""),
                    ]
                except (TypeError, ValueError):
                    continue
    return links


def _expand_single_subgraph_blueprint(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Expand a single-instance ComfyUI blueprint (``definitions.subgraphs``).

    Newer ComfyUI blueprints store the whole graph inside the file's inline
    subgraph definition and expose one outer instance carrying default widget
    overrides.  When that shape is detected we inline the inner nodes and apply
    the outer overrides to virtual inputs (``origin_id == -10``) so the regular
    UI→API converter can handle them.  More complex outer graphs stay on the
    honest boundary path.
    """

    outer_nodes = payload.get("nodes") or []
    if len(outer_nodes) != 1 or payload.get("links"):
        return None
    outer = outer_nodes[0]
    if not isinstance(outer, dict):
        return None
    type_id = str(outer.get("type") or "")
    definitions = payload.get("definitions")
    subgraphs = definitions.get("subgraphs") if isinstance(definitions, dict) else None
    if not isinstance(subgraphs, list):
        return None
    sg = next((s for s in subgraphs if isinstance(s, dict) and str(s.get("id")) == type_id), None)
    if sg is None:
        return None
    inner_nodes = sg.get("nodes")
    if not isinstance(inner_nodes, list) or not inner_nodes:
        return None

    # Deep copy nodes so overrides never mutate the caller's payload.
    nodes: list[dict[str, Any]] = []
    for raw_node in inner_nodes:
        if isinstance(raw_node, dict):
            nodes.append(json.loads(json.dumps(raw_node)))
    by_id = {n.get("id"): n for n in nodes if isinstance(n.get("id"), int)}
    raw_inputs = sg.get("inputs")
    sg_inputs: list[Any] = raw_inputs if isinstance(raw_inputs, list) else []
    raw_outer_named = outer.get("widgets_values_named")
    outer_named: dict[str, Any] = raw_outer_named if isinstance(raw_outer_named, dict) else {}
    raw_outer_values = outer.get("widgets_values")
    outer_values: list[Any] = raw_outer_values if isinstance(raw_outer_values, list) else []

    links = _normalize_ui_links(sg.get("links"))
    for link in links.values():
        if len(link) < 5:
            continue
        origin_id, origin_slot, target_id, target_slot = link[1], link[2], link[3], link[4]
        if origin_id != -10:
            continue
        target = by_id.get(target_id)
        if target is None or not isinstance(target_slot, int):
            continue
        raw_target_inputs = target.get("inputs")
        target_inputs: list[Any] = raw_target_inputs if isinstance(raw_target_inputs, list) else []
        if not (0 <= target_slot < len(target_inputs)):
            continue
        entry = target_inputs[target_slot]
        if not isinstance(entry, dict):
            continue
        entry["link"] = None
        input_def = sg_inputs[origin_slot] if isinstance(origin_slot, int) and 0 <= origin_slot < len(sg_inputs) else {}
        input_name = str(input_def.get("name") or "") if isinstance(input_def, dict) else ""
        override: Any = None
        has_override = False
        if input_name in outer_named:
            override = outer_named[input_name]
            has_override = True
        elif isinstance(origin_slot, int) and origin_slot < len(outer_values):
            override = outer_values[origin_slot]
            has_override = True
        if has_override:
            named = target.get("widgets_values_named")
            if not isinstance(named, dict):
                named = {}
                target["widgets_values_named"] = named
            entry_name = str(entry.get("name") or input_name)
            named[entry_name] = override
            widget = entry.get("widget")
            if isinstance(widget, dict) and widget.get("name"):
                named[str(widget["name"])] = override
            values = target.get("widgets_values")
            if isinstance(values, list) and 0 <= target_slot < len(values):
                values[target_slot] = override

    # Keep only links between real inner nodes; virtual -10/-20 links are gone.
    real_links = [link for link in links.values() if not (link[1] in (-10, -20) or link[3] in (-10, -20))]
    return {"nodes": nodes, "links": real_links}


def ui_to_api(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Best-effort UI→API conversion for plain nodes and single-instance blueprints.

    Single-instance inline subgraph blueprints are expanded first.  Other
    subgraph / blueprint wrapped nodes (UUID type ids) cannot be expanded
    without the ComfyUI runtime; they are listed in ``boundary`` and excluded
    from the resulting API graph.
    """

    expanded = _expand_single_subgraph_blueprint(payload)
    if expanded is not None:
        payload = expanded

    links = _normalize_ui_links(payload.get("links"))

    nodes_by_id: dict[int, dict[str, Any]] = {}
    for node in payload.get("nodes") or []:
        if isinstance(node, dict) and isinstance(node.get("id"), int):
            nodes_by_id[node["id"]] = node

    api: dict[str, Any] = {}
    boundary_notes: list[str] = []
    skipped: list[str] = []

    for node_id, node in nodes_by_id.items():
        type_name = str(node.get("type") or "")
        if _UUID_RE.match(type_name):
            skipped.append(f"节点 {node_id}（子图/蓝图节点 {type_name[:8]}…）")
            continue
        inputs_out: dict[str, Any] = {}
        for entry in node.get("inputs") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "")
            link = entry.get("link")
            if link is not None:
                link_record = links.get(int(link))
                if link_record and len(link_record) >= 3:
                    inputs_out[name] = [str(link_record[1]), int(link_record[2])]
                else:
                    inputs_out[name] = None
            else:
                inputs_out[name] = _widget_value(entry, node)
        api[str(node_id)] = {"class_type": type_name, "inputs": inputs_out}

    if skipped:
        boundary_notes.append(
            "以下节点来自子图/蓝图封装，未在应用内展开；请在 ComfyUI 中打开后另存为 API 工作流，"
            "或直接选用已转换的内置包：" + "、".join(skipped)
        )

    report = {
        "valid": bool(api),
        "errors": [] if api else ["UI 工作流中没有可转换的普通节点"],
        "warnings": [],
        "unknown_nodes": [],
        "missing_models": [],
        "placeholders": [],
        "boundary": "；".join(boundary_notes),
    }
    return api, report


def load_workflow_file(path: Path) -> dict[str, Any]:
    """Read a workflow JSON file; raises ``FileNotFoundError`` / ``JSONDecodeError``."""

    return json.loads(path.read_text(encoding="utf-8"))


def resolve_pack_graph(
    pack: dict[str, Any],
    comfy_root: Path | None = None,
    *,
    models_dir: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve an executable API graph for a workflow pack.

    A pack carries either an inline ``workflow`` API graph, or a
    ``workflow_ref`` (``{"path": ..., "origin": ...}``) pointing at a local
    ComfyUI workflow file.  Returns ``(graph, report)``; ``graph`` is ``{}``
    when nothing executable could be resolved.
    """

    inline = pack.get("workflow")
    if isinstance(inline, dict) and inline:
        report = validate_api_graph(inline, models_dir=models_dir)
        return inline, report

    def _fallback_report(warning: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Legacy PNG fallback workflows are NEVER executable real products.

        The old LoadImage→ImageScale→SaveImage fallback used to be submitted and
        its PNG passed off as a video/upscale result. We now return an empty
        graph with ``fallback_used``/``simulated`` and an explicit error so
        callers fail closed or mark the stage as a placeholder.
        """

        fallback = pack.get("fallback_workflow")
        if not isinstance(fallback, dict) or not fallback:
            return None
        return {}, {
            "valid": False,
            "errors": [
                warning,
                "兜底缩放 PNG 工作流不能作为真实视频/超分/白模产物提交（已失败关闭）",
            ],
            "warnings": [],
            "unknown_nodes": [],
            "missing_models": [],
            "placeholders": [],
            "boundary": "",
            "fallback_used": True,
            "simulated": True,
        }

    ref = pack.get("workflow_ref") or {}
    rel = str(ref.get("path") or "") if isinstance(ref, dict) else ""
    if not rel or (comfy_root is None and not Path(rel).is_absolute()):
        bundled = _fallback_report(
            "未找到可用的本机 ComfyUI 蓝图/工作流目录，已使用随包内置的兜底工作流；真实生成能力取决于本机模型与节点。"
        )
        if bundled is not None:
            return bundled
        return {}, {
            "valid": False,
            "errors": ["该工作流包尚未绑定可执行的 API 工作流或本地工作流路径"],
            "warnings": [],
            "unknown_nodes": [],
            "missing_models": [],
            "placeholders": [],
            "boundary": "",
        }

    if Path(rel).is_absolute():
        candidate = Path(rel)
    else:
        assert comfy_root is not None
        candidate = (comfy_root / rel).resolve()
    if not candidate.is_file():
        bundled = _fallback_report(
            f"本机未找到蓝图/工作流文件：{rel}，已使用随包内置兜底工作流；安装完整 ComfyUI 蓝图后会自动切换。"
        )
        if bundled is not None:
            return bundled
        return {}, {
            "valid": False,
            "errors": [f"引用的本地工作流不存在：{rel}"],
            "warnings": [],
            "unknown_nodes": [],
            "missing_models": [],
            "placeholders": [],
            "boundary": "",
        }

    try:
        payload = load_workflow_file(candidate)
    except (OSError, json.JSONDecodeError) as exc:
        return {}, {
            "valid": False,
            "errors": [f"工作流文件读取失败：{exc}"],
            "warnings": [],
            "unknown_nodes": [],
            "missing_models": [],
            "placeholders": [],
            "boundary": "",
        }

    fmt = detect_format(payload)
    graph: dict[str, Any] = {}
    ui_report: dict[str, Any] = {}
    if fmt == "api":
        graph = payload
    elif fmt == "ui":
        graph, ui_report = ui_to_api(payload)
    else:
        return {}, {
            "valid": False,
            "errors": ["无法识别的工作流格式"],
            "warnings": [],
            "unknown_nodes": [],
            "missing_models": [],
            "placeholders": [],
            "boundary": "",
        }

    applied: list[str] = []
    fallbacks = pack.get("model_fallbacks")
    if graph and isinstance(fallbacks, dict):
        for node in graph.values():
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                continue
            for key, value in list(node["inputs"].items()):
                if not isinstance(value, str) or value not in fallbacks:
                    continue
                replacement = str(fallbacks.get(value) or "")
                if not replacement:
                    continue
                if models_dir is not None and not _find_model_file(models_dir, replacement):
                    continue
                node["inputs"][key] = replacement
                label = f"{value} → {replacement}"
                if label not in applied:
                    applied.append(label)

    report = validate_api_graph(graph, models_dir=models_dir)
    if fmt == "ui":
        report["boundary"] = str(ui_report.get("boundary") or "")
        report["valid"] = bool(graph) and not report["errors"] and not report["boundary"]
    if applied:
        report["model_fallbacks_applied"] = applied
        report["warnings"].insert(0, "已按本机模型回退：" + "、".join(applied))
    return graph, report


def trial_run(
    endpoint: str,
    graph: dict[str, Any],
    *,
    prompt_id: str | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Submit a graph to a live ComfyUI and read back history.

    When ``endpoint`` is empty the call becomes a dry-run that only validates
    the graph locally.  Never raises on transport problems; failures are
    recorded in the report so callers can show the real boundary.
    """

    endpoint = str(endpoint or "").rstrip("/")
    if not endpoint:
        local = validate_api_graph(graph)
        return {
            "mode": "dry-run",
            "submitted": False,
            "prompt_id": "",
            "history": {},
            "completed": False,
            "node_errors": [],
            "boundary": local["boundary"],
            "warnings": local["warnings"],
        }

    body = json.dumps({"prompt": graph, "client_id": prompt_id or "lah-drama-trial"}).encode("utf-8")
    req = urllib.request.Request(
        endpoint + "/prompt",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            submitted = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except urllib.error.HTTPError as exc:
        # ComfyUI returns 400 with a JSON body describing node validation errors.
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - best-effort error body
            raw = ""
        detail: dict[str, Any] = {}
        try:
            detail = json.loads(raw or "{}")
        except (TypeError, ValueError):
            detail = {}
        node_errors = detail.get("node_errors") or detail.get("error") or (raw[:500] if raw else {})
        raw_error = detail.get("error")
        error_info: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
        message = str(error_info.get("message") or error_info.get("details") or "").strip()
        boundary = f"提交到 ComfyUI 失败：{exc}"
        if message:
            boundary += f"（{message}）"
        return {
            "mode": "live",
            "submitted": False,
            "prompt_id": "",
            "history": {},
            "completed": False,
            "node_errors": node_errors,
            "boundary": boundary,
            "warnings": [],
        }
    except urllib.error.URLError as exc:
        return {
            "mode": "live",
            "submitted": False,
            "prompt_id": "",
            "history": {},
            "completed": False,
            "node_errors": [],
            "boundary": f"提交到 ComfyUI 失败：{exc}",
            "warnings": [],
        }

    new_prompt_id = str(submitted.get("prompt_id") or "")
    node_errors = submitted.get("node_errors") or submitted.get("error") or {}
    history: dict[str, Any] = {}
    if new_prompt_id:
        # Minimal validation graphs finish in well under a second; poll briefly
        # so callers can distinguish "queued" from "actually executed".
        import time

        deadline = time.monotonic() + max(1.0, min(timeout, 15.0))
        while True:
            try:
                with urllib.request.urlopen(endpoint + f"/history/{new_prompt_id}", timeout=timeout) as resp:
                    history = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            except urllib.error.URLError:
                history = {}
            if history.get(new_prompt_id) or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
    return {
        "mode": "live",
        "submitted": bool(new_prompt_id),
        "prompt_id": new_prompt_id,
        "history": history,
        "completed": bool(new_prompt_id and history.get(new_prompt_id)),
        "node_errors": node_errors,
        "boundary": "",
        "warnings": [],
    }


__all__ = [
    "KNOWN_CORE_NODES",
    "detect_format",
    "load_workflow_file",
    "resolve_pack_graph",
    "trial_run",
    "ui_to_api",
    "validate_api_graph",
]
