"""Unified tool registry shared by the MCP server and the NL assistant."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.services.endpoints import EndpointError, EndpointService
from local_ai_hub.lifecycle.services.external_mcp import TOOL_PREFIX
from local_ai_hub.lifecycle.services.onboarding import OnboardingError

ToolHandler = Callable[[dict[str, Any]], Any]


class ToolError(DeployError):
    """Tool invocation error surfaced to MCP clients / the assistant."""


def _plan_brief(item: dict[str, Any]) -> dict[str, Any]:
    model = item.get("model") or {}
    return {
        "model_id": model.get("id"),
        "name": model.get("name"),
        "category": model.get("category"),
        "runtime": model.get("runtime"),
        "size_gb": model.get("size_gb"),
        "min_vram_gb": model.get("min_vram_gb"),
        "recommended_vram_gb": model.get("recommended_vram_gb"),
        "fit": item.get("fit"),
        "fit_label": item.get("fit_label"),
        "usable": item.get("usable"),
        "score": item.get("score"),
        "reasons": item.get("reasons") or [],
        "warnings": item.get("warnings") or [],
        "support_level": model.get("support_level"),
    }


def _model_brief(record: dict[str, Any]) -> dict[str, Any]:
    meta = record.get("metadata") or {}
    return {
        "uid": record.get("uid"),
        "name": record.get("name"),
        "model_id": record.get("model_id"),
        "category": record.get("category"),
        "source": record.get("source"),
        "runtime": record.get("runtime"),
        "runtime_model": record.get("runtime_model"),
        "status": record.get("status"),
        "endpoint": record.get("endpoint"),
        "port": record.get("port"),
        "install_path": record.get("install_path"),
        "size_gb": record.get("size_gb"),
        "workbench_type": meta.get("workbench_type"),
        "deployment_id": meta.get("deployment_id"),
    }


def _dep_brief(dep: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": dep.get("id"),
        "model_id": dep.get("model_id"),
        "model_name": dep.get("model_name"),
        "runtime": dep.get("runtime"),
        "status": dep.get("status"),
        "progress": dep.get("progress"),
        "current_stage": dep.get("current_stage"),
        "error": dep.get("error"),
        "created_at": dep.get("created_at"),
        "finished_at": dep.get("finished_at"),
    }


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class ToolRegistry:
    """Declarative tool table. ``write=True`` tools are gated by MCP write access."""

    def __init__(self, container: Any):
        self.c = container
        self._tools: dict[str, dict[str, Any]] = {}
        self._register_all()

    # -------------------------------------------------------------- registry
    def _add(
        self,
        name: str,
        description: str,
        properties: dict[str, Any],
        handler: ToolHandler,
        required: list[str] | None = None,
        write: bool = False,
    ) -> None:
        self._tools[name] = {
            "name": name,
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": required or [],
                "additionalProperties": False,
            },
            "write": write,
            "handler": handler,
        }

    def list_tools(self) -> list[dict[str, Any]]:
        tools = [
            {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"], "write": t["write"]}
            for t in self._tools.values()
        ]
        for ext in self._external_tools():
            tools.append(
                {
                    "name": ext["name"],
                    "description": ext["description"],
                    "inputSchema": ext["inputSchema"],
                    "write": ext["write"],
                    "external": True,
                    "server_id": ext.get("server_id"),
                }
            )
        return tools

    def has_tool(self, name: str) -> bool:
        if name in self._tools:
            return True
        return any(t["name"] == name for t in self._external_tools())

    def _external_tools(self) -> list[dict[str, Any]]:
        svc = getattr(self.c, "external_mcp", None)
        if svc is None:
            return []
        try:
            return list(svc.registry_tools())
        except Exception:  # noqa: BLE001 - the external bridge must never break the core tool list
            return []

    def _execute_external(self, name: str, arguments: Any, allow_write: bool) -> Any:
        if not allow_write:
            raise ToolError(
                "写操作已被禁用：外部 MCP 工具会操作 Blender 等外部应用，需要开启「MCP 写访问权限」（mcp_write_access）。"
            )
        svc = getattr(self.c, "external_mcp", None)
        if svc is None:
            raise ToolError("外部 MCP 桥接不可用")
        if name not in {t["name"] for t in self._external_tools()}:
            raise ToolError(f"外部 MCP 工具不可用：{name}（对应服务器可能已停用、被屏蔽或尚未探测）")
        args = arguments or {}
        if not isinstance(args, dict):
            raise ToolError("arguments 必须是对象")
        try:
            return svc.call_qualified(name, args)
        except ToolError:
            raise
        except DeployError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"外部 MCP 工具执行失败：{exc.__class__.__name__}: {exc}") from exc

    def execute(self, name: str, arguments: dict[str, Any] | None = None, allow_write: bool = False) -> Any:
        tool = self._tools.get(name)
        if not tool:
            if str(name).startswith(TOOL_PREFIX):
                return self._execute_external(name, arguments, allow_write)
            raise ToolError(f"未知工具：{name}")
        if tool["write"] and not allow_write:
            raise ToolError("写操作已被禁用：请在设置的 MCP 功能开关中开启「MCP 写访问权限」（mcp_write_access）。")
        args = arguments or {}
        if not isinstance(args, dict):
            raise ToolError("arguments 必须是对象")
        allowed = set(tool["inputSchema"]["properties"].keys())
        extra = set(args.keys()) - allowed
        if extra:
            raise ToolError(f"参数不支持：{', '.join(sorted(extra))}；允许的参数：{', '.join(sorted(allowed)) or '无'}")
        missing = [k for k in tool["inputSchema"]["required"] if k not in args]
        if missing:
            raise ToolError(f"缺少必填参数：{', '.join(missing)}")
        try:
            return tool["handler"](args)
        except ToolError:
            raise
        except KeyError as exc:
            raise ToolError(str(exc).strip("'\"")) from exc
        except DeployError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"工具执行失败：{exc.__class__.__name__}: {exc}") from exc

    # --------------------------------------------------------------- helpers
    def _arg(self, args: dict[str, Any], key: str, default: Any = None) -> Any:
        value = args.get(key, default)
        return default if value is None else value

    # -------------------------------------------------------------- register
    def _register_all(self) -> None:
        c = self.c

        # ---------------------------------------------------------- read tools
        def get_hardware(args: dict[str, Any]) -> dict[str, Any]:
            bundle = c.hardware_bundle(refresh=_bool(args.get("refresh"), False))
            hw = bundle["hardware"]
            return {
                "hardware": {
                    "tier": hw.get("tier"),
                    "tier_label": hw.get("tier_label"),
                    "cpu": hw.get("cpu"),
                    "memory": hw.get("memory"),
                    "gpus": hw.get("gpus"),
                    "accelerator": hw.get("accelerator"),
                    "disks": hw.get("disks"),
                    "summary": hw.get("summary"),
                },
                "data_disk": bundle.get("data_disk"),
                "toolchain": [
                    {
                        "id": t["id"],
                        "name": t["name"],
                        "status": t["status"],
                        "version": t.get("version"),
                        "path": t.get("path"),
                        "detail": t.get("detail"),
                    }
                    for t in bundle["toolchain"]
                ],
                "advice": bundle.get("toolchain_advice"),
            }

        self._add(
            "get_hardware",
            "检测本机 CPU / GPU / 显存 / 内存 / 磁盘与工具链（CUDA、Ollama、ComfyUI 等）状态。",
            {"refresh": {"type": "boolean", "description": "true 表示重新实时检测"}},
            get_hardware,
        )

        def get_recommendations(args: dict[str, Any]) -> dict[str, Any]:
            plan = c.plan(refresh=_bool(args.get("refresh"), False))
            return {
                "plan_id": plan.get("plan_id"),
                "generated_at": plan.get("generated_at"),
                "tier_label": plan.get("tier_label"),
                "summary": plan.get("summary"),
                "estimated_total_download_gb": plan.get("estimated_total_download_gb"),
                "estimated_minutes": plan.get("estimated_minutes"),
                "warnings": plan.get("warnings"),
                "toolchain_advice": plan.get("toolchain_advice"),
                "categories": [
                    {
                        "category": cat["category"],
                        "name": cat["name"],
                        "primary": _plan_brief(cat["primary"]) if cat.get("primary") else None,
                        "alternatives": [_plan_brief(a) for a in cat.get("alternatives") or []],
                        "nearest_infeasible": [_plan_brief(a) for a in cat.get("nearest_infeasible") or []],
                        "note": cat.get("note"),
                    }
                    for cat in plan.get("categories", [])
                ],
            }

        self._add(
            "get_recommendations",
            "按文本/图像/视频/3D 四个品类生成或读取当前硬件的适配部署方案（首选模型、备选、不满足项）。",
            {"refresh": {"type": "boolean", "description": "true 表示重新检测硬件并生成方案"}},
            get_recommendations,
        )

        def list_catalog_models(args: dict[str, Any]) -> dict[str, Any]:
            payload = c.catalog_payload(
                category=args.get("category"),
                query=args.get("query"),
                runtime=args.get("runtime"),
                source_type=args.get("source_type"),
            )
            items = payload["models"]
            if _bool(args.get("only_usable"), False):
                items = [m for m in items if (m.get("fit") or {}).get("usable")]
            return {
                "total": len(items),
                "hardware_tier_label": payload.get("hardware_tier_label"),
                "models": [
                    {
                        "id": m["id"],
                        "name": m["name"],
                        "category": m["category"],
                        "runtime": m["runtime"],
                        "source_type": c.catalog.model_source(m),
                        "uncensored": bool(m.get("uncensored")),
                        "community_pick": bool(m.get("community_pick")),
                        "community_note": m.get("community_note"),
                        "community_links": m.get("community_links") or [],
                        "vendor": m.get("vendor"),
                        "size_gb": m.get("size_gb"),
                        "min_vram_gb": m.get("min_vram_gb"),
                        "recommended_vram_gb": m.get("recommended_vram_gb"),
                        "support_level": m.get("support_level"),
                        "fit": (m.get("fit") or {}).get("fit"),
                        "fit_label": (m.get("fit") or {}).get("fit_label"),
                        "usable": (m.get("fit") or {}).get("usable"),
                        "description": m.get("description"),
                    }
                    for m in items
                ],
            }

        try:
            _cat_stats = c.catalog.stats()
            _by_source = _cat_stats.get("by_source") or {}
            _cat_count_text = (
                f"（共 {int(_cat_stats.get('total') or 0)} 个可选模型：官方 {int(_by_source.get('official') or 0)}"
                f" + 社区 {int(_by_source.get('community') or 0)}）"
            )
        except Exception:  # noqa: BLE001
            _cat_count_text = ""
        self._add(
            "list_catalog_models",
            f"列出平台模型库{_cat_count_text}及当前硬件适配评级，可按品类/关键词/运行时/模型来源过滤，返回结果含 2026-12 社区口碑标记 community_pick、调研说明 community_note 以及已校验的国内社区直达链接 community_links（魔搭 / AtomGit / OpenCSG）。",
            {
                "category": {"type": "string", "enum": ["text", "image", "video", "3d"]},
                "query": {"type": "string"},
                "runtime": {"type": "string", "enum": ["ollama", "comfyui", "python"]},
                "source_type": {"type": "string", "enum": ["official", "community"]},
                "only_usable": {"type": "boolean"},
            },
            list_catalog_models,
        )

        def list_installed_models(args: dict[str, Any]) -> dict[str, Any]:
            models = c.engine.list_models(
                category=args.get("category"),
                source=args.get("source"),
                status=args.get("status"),
                refresh=_bool(args.get("refresh"), False),
            )
            return {"total": len(models), "stats": c.engine.model_stats(), "models": [_model_brief(m) for m in models]}

        self._add(
            "list_installed_models",
            "列出统一模型库中已部署（managed）与扫描接入（discovered）的全部本地模型。",
            {
                "category": {"type": "string", "enum": ["text", "image", "video", "3d"]},
                "source": {"type": "string", "enum": ["managed", "discovered"]},
                "status": {"type": "string"},
                "refresh": {"type": "boolean"},
            },
            list_installed_models,
        )

        def get_model_status(args: dict[str, Any]) -> dict[str, Any]:
            record = c.store.get_model(str(args["uid"]))
            if not record:
                raise ToolError(f"模型不存在：{args['uid']}")
            return {"model": _model_brief(record), "metadata": record.get("metadata") or {}}

        self._add(
            "get_model_status",
            "查询某个已接入模型的详细状态与元数据（ComfyUI 根目录、checkpoint、部署记录等）。",
            {"uid": {"type": "string", "description": "模型唯一标识，如 managed:qwen3-0.6b 或 local:ollama:xxxx"}},
            get_model_status,
            required=["uid"],
        )

        def list_deployments(args: dict[str, Any]) -> dict[str, Any]:
            limit = int(self._arg(args, "limit", 10))
            deps = c.engine.list_deployments(limit=max(1, min(limit, 50)))
            return {"deployments": [_dep_brief(d) for d in deps]}

        self._add(
            "list_deployments",
            "列出最近的模型部署任务及状态。",
            {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
            list_deployments,
        )

        def get_deployment(args: dict[str, Any]) -> dict[str, Any]:
            return c.engine.get_deployment(str(args["deployment_id"]))

        self._add(
            "get_deployment",
            "查看单个部署任务的 7 个阶段（预检/运行时/下载/配置/依赖/启动/验证）进度与结果。",
            {"deployment_id": {"type": "string"}},
            get_deployment,
            required=["deployment_id"],
        )

        def get_deployment_logs(args: dict[str, Any]) -> dict[str, Any]:
            data = c.engine.get_logs(str(args["deployment_id"]), tail=int(self._arg(args, "tail", 80)))
            data["content"] = data.get("content", "")[:6000]
            return data

        self._add(
            "get_deployment_logs",
            "读取部署任务的日志尾部内容。",
            {"deployment_id": {"type": "string"}, "tail": {"type": "integer", "minimum": 1, "maximum": 2000}},
            get_deployment_logs,
            required=["deployment_id"],
        )

        def list_workbench_models(args: dict[str, Any]) -> dict[str, Any]:
            return {"models": c.workbench.list_models()}

        self._add(
            "list_workbench_models",
            "列出工作台可用/不可用的模型、工作台类型（chat/image/video/3d）及默认参数。",
            {},
            list_workbench_models,
        )

        def get_comfyui_status(args: dict[str, Any]) -> dict[str, Any]:
            return c.workbench.comfyui_status()

        self._add(
            "get_comfyui_status",
            "检测本机 ComfyUI 是否已安装/正在运行，返回访问地址、工作流目录与已保存的漫剧工作流数量。",
            {},
            get_comfyui_status,
        )

        def scan_local_models(args: dict[str, Any]) -> dict[str, Any]:
            summary = c.discovery.scan()
            return {
                "scanned_at": summary["scanned_at"],
                "duration_ms": summary["duration_ms"],
                "found": summary["found"],
                "added": summary["added"],
                "updated": summary["updated"],
                "removed": summary["removed"],
                "by_category": summary["by_category"],
                "by_runtime": summary["by_runtime"],
                "errors": summary["errors"],
                "models": [_model_brief(m) for m in c.store.list_models(source="discovered")],
            }

        self._add(
            "scan_local_models",
            "主动扫描本机已部署的第三方模型（Ollama、ComfyUI、HuggingFace 缓存、GGUF、LM Studio）并接入统一模型库。",
            {},
            scan_local_models,
        )

        def get_settings(args: dict[str, Any]) -> dict[str, Any]:
            return c.settings.describe()

        self._add("get_settings", "读取平台当前设置（简单/专业模式、功能开关、助手模型等）。", {}, get_settings)

        def list_skills(args: dict[str, Any]) -> dict[str, Any]:
            return c.skills.overview()

        self._add("list_skills", "列出项目技能管理体系中的技能（如 UI/UX Pro Max）及其状态。", {}, list_skills)

        def get_coding_tools(args: dict[str, Any]) -> dict[str, Any]:
            return c.coding_tools.overview()

        self._add(
            "get_coding_tools",
            "查看本地文本模型服务状态，以及 DSH / Claude Code / Codex / OpenClaw / OpenCode 的安装与接入状态。",
            {},
            get_coding_tools,
        )

        # --------------------------------------------------------- write tools
        def deploy_model(args: dict[str, Any]) -> dict[str, Any]:
            dep = c.engine.submit(
                str(args["model_id"]),
                runtime=args.get("runtime"),
                options={"force": _bool(args.get("force"), False)},
            )
            c.invalidate_plan()
            return _dep_brief(dep)

        self._add(
            "deploy_model",
            "一键部署指定模型：自动完成环境预检、运行时准备、下载、配置、依赖安装、服务启动与验证。任务异步执行，可用 get_deployment 查询进度。",
            {
                "model_id": {"type": "string", "description": "模型库中的模型 id，如 qwen3-0.6b、sdxl-base-1.0"},
                "runtime": {"type": "string", "description": "可选，覆盖默认运行时（ollama/comfyui/python）"},
                "force": {"type": "boolean", "description": "已部署时是否强制重新部署"},
            },
            deploy_model,
            required=["model_id"],
            write=True,
        )

        def manage_existing_gguf(args: dict[str, Any]) -> dict[str, Any]:
            dep = c.engine.submit_existing_gguf(
                model_uid=args.get("model_uid"),
                model_path=args.get("model_path"),
                options=dict(args.get("options") or {}),
            )
            c.invalidate_plan()
            return _dep_brief(dep)

        self._add(
            "manage_existing_gguf",
            "显式把本机已有的 GGUF 交给受信 llama.cpp 托管：只读引用既有 .gguf 文件，不下载、不复制、不改写原文件；"
            "可选择已扫描接入的 GGUF 记录（model_uid）或本地 .gguf 路径（model_path）。任务异步执行，可用 get_deployment 查询进度。",
            {
                "model_uid": {"type": "string", "description": "已扫描接入的 GGUF 模型记录 uid，如 local:gguf:xxxxxxxxxx"},
                "model_path": {"type": "string", "description": "本地既有 .gguf 文件绝对路径（与 model_uid 二选一）"},
                "options": {
                    "type": "object",
                    "description": "可选参数：port（端口）、alias（模型别名）、ctx_size、n_gpu_layers、force、llama_cpp_dir",
                },
            },
            manage_existing_gguf,
            write=True,
        )

        def cancel_deployment(args: dict[str, Any]) -> dict[str, Any]:
            return _dep_brief(c.engine.cancel(str(args["deployment_id"])))

        self._add(
            "cancel_deployment",
            "取消正在进行的部署任务。",
            {"deployment_id": {"type": "string"}},
            cancel_deployment,
            required=["deployment_id"],
            write=True,
        )

        def pause_deployment(args: dict[str, Any]) -> dict[str, Any]:
            return _dep_brief(c.engine.pause(str(args["deployment_id"])))

        self._add(
            "pause_deployment",
            "暂停正在进行的部署任务：保留已下载的 .part 断点文件，之后可用 resume_deployment 继续。仅 queued/running 任务可暂停。",
            {"deployment_id": {"type": "string"}},
            pause_deployment,
            required=["deployment_id"],
            write=True,
        )

        def resume_deployment(args: dict[str, Any]) -> dict[str, Any]:
            dep = c.engine.resume(str(args["deployment_id"]))
            c.invalidate_plan()
            return _dep_brief(dep)

        self._add(
            "resume_deployment",
            "从 paused / cancelled / failed 的部署任务创建续传任务（返回新的 deployment_id，复用已有 .part 断点）；已成功或仍在运行的任务会被拒绝。",
            {"deployment_id": {"type": "string"}},
            resume_deployment,
            required=["deployment_id"],
            write=True,
        )

        def cleanup_deployment_partial(args: dict[str, Any]) -> dict[str, Any]:
            return c.engine.cleanup_partial(str(args["deployment_id"]))

        self._add(
            "cleanup_deployment_partial",
            "清理 paused / cancelled / failed 部署任务留下的未完成 .part 文件与工作目录；正在进行或已成功的任务会被拒绝，存在其他活跃/保留断点的任务时不会清扫共享 .part 文件。",
            {"deployment_id": {"type": "string"}},
            cleanup_deployment_partial,
            required=["deployment_id"],
            write=True,
        )

        def start_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.start_model(str(args["uid"])))

        self._add(
            "start_model",
            "启动已接入的模型服务（第三方模型会检查其端点是否在线）。",
            {"uid": {"type": "string"}},
            start_model,
            required=["uid"],
            write=True,
        )

        def stop_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.stop_model(str(args["uid"])))

        self._add(
            "stop_model",
            "停止已部署的模型服务（第三方模型仅更新接入状态）。",
            {"uid": {"type": "string"}},
            stop_model,
            required=["uid"],
            write=True,
        )

        def restart_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.restart_model(str(args["uid"])))

        self._add(
            "restart_model",
            "重启已部署的模型服务。",
            {"uid": {"type": "string"}},
            restart_model,
            required=["uid"],
            write=True,
        )

        def enter_comfyui(args: dict[str, Any]) -> dict[str, Any]:
            return c.workbench.enter_comfyui()

        self._add(
            "enter_comfyui",
            "进入本机 ComfyUI 进行 AI 漫剧创作：若 ComfyUI 未运行则自动启动，返回可在浏览器打开的访问地址。",
            {},
            enter_comfyui,
            write=True,
        )

        def stop_comfyui(args: dict[str, Any]) -> dict[str, Any]:
            return c.workbench.stop_comfyui()

        self._add(
            "stop_comfyui",
            "停止由本工作台启动的 ComfyUI 服务并释放显存；外部手动启动或第三方接入的实例不会被停止。",
            {},
            stop_comfyui,
            write=True,
        )

        def uninstall_model(args: dict[str, Any]) -> dict[str, Any]:
            return c.engine.uninstall_model(str(args["uid"]))

        self._add(
            "uninstall_model",
            "卸载平台部署的模型（停止服务并清理安装目录）；对扫描接入的第三方模型只移除接入记录，不删除原文件。",
            {"uid": {"type": "string"}},
            uninstall_model,
            required=["uid"],
            write=True,
        )

        def set_mode(args: dict[str, Any]) -> dict[str, Any]:
            desc = c.settings.set_mode(str(args["mode"]))
            c.invalidate_plan()
            return {"mode": desc["mode"], "features": desc["features"], "locked_features": desc["locked_features"]}

        self._add(
            "set_mode",
            "切换界面与功能模式：simple（默认极简）或 complex（专业模式，解锁全部高级功能开关）。",
            {"mode": {"type": "string", "enum": ["simple", "complex"]}},
            set_mode,
            required=["mode"],
            write=True,
        )

        def set_settings(args: dict[str, Any]) -> dict[str, Any]:
            patch = args.get("patch")
            if not isinstance(patch, dict):
                raise ToolError('patch 必须是对象，例如 {"features":{"nl_control":true}}')
            desc = c.settings.update(patch)
            c.invalidate_plan()
            return {"mode": desc["mode"], "features": desc["features"]}

        self._add(
            "set_settings",
            "修改平台设置（features 开关、assistant 助手配置、scan 扫描目录、deploy 等）。",
            {"patch": {"type": "object", "description": "与设置接口一致的局部更新对象"}},
            set_settings,
            required=["patch"],
            write=True,
        )

        # --------------------------------------------------- generation tools
        def run_workbench(args: dict[str, Any]) -> dict[str, Any]:
            model_uid = str(args["model_uid"])
            payload = {k: v for k, v in args.items() if k != "model_uid"}
            result = c.workbench.run(model_uid, payload)
            return {
                "generation_id": result.get("generation_id"),
                "kind": result.get("kind"),
                "status": result.get("status"),
                "text": result.get("text"),
                "metrics": result.get("metrics"),
                "images": result.get("images"),
                "params": result.get("params"),
            }

        self._add(
            "run_workbench",
            "在统一工作台调用指定模型：文本模型对话（prompt），图像模型按文本生成图片（prompt/negative_prompt/width/height/steps/cfg/seed）。",
            {
                "model_uid": {"type": "string"},
                "prompt": {"type": "string"},
                "negative_prompt": {"type": "string"},
                "width": {"type": "integer"},
                "height": {"type": "integer"},
                "steps": {"type": "integer"},
                "cfg": {"type": "number"},
                "seed": {"type": "integer"},
                "temperature": {"type": "number"},
                "max_tokens": {"type": "integer"},
                "system_prompt": {"type": "string"},
            },
            run_workbench,
            required=["model_uid", "prompt"],
        )

        def chat_with_model(args: dict[str, Any]) -> dict[str, Any]:
            payload: dict[str, Any] = {"prompt": args["prompt"], "type": "chat"}
            for key in ("temperature", "max_tokens", "system_prompt", "messages"):
                if key in args:
                    payload[key] = args[key]
            result = c.workbench.run(str(args["model_uid"]), payload)
            return {
                "text": result.get("text"),
                "metrics": result.get("metrics"),
                "generation_id": result.get("generation_id"),
            }

        self._add(
            "chat_with_model",
            "用指定的本地文本模型完成一次对话（支持 Ollama 运行时与 llama-server / LM Studio 等 OpenAI 兼容端点）。",
            {
                "model_uid": {"type": "string"},
                "prompt": {"type": "string"},
                "system_prompt": {"type": "string"},
                "temperature": {"type": "number"},
                "max_tokens": {"type": "integer"},
            },
            chat_with_model,
            required=["model_uid", "prompt"],
        )

        def connect_coding_tool(args: dict[str, Any]) -> dict[str, Any]:
            return c.coding_tools.apply(
                str(args["tool_id"]),
                model_alias=args.get("model_alias"),
            )

        self._add(
            "connect_coding_tool",
            "把本机文本模型一键接入编程工具（dsh / claude_code / codex / openclaw / opencode，或 tool_id=all 一键接入全部已安装工具），写入配置前自动备份并生成启动脚本。",
            {
                "tool_id": {
                    "type": "string",
                    "enum": ["all", *("dsh", "claude_code", "codex", "openclaw", "opencode")],
                },
                "model_alias": {"type": "string"},
            },
            connect_coding_tool,
            required=["tool_id"],
            write=True,
        )

        # ------------------------------------------------------ onboarding wizard
        def get_onboarding_state(args: dict[str, Any]) -> dict[str, Any]:
            state = c.onboarding.state()
            return {
                "status": state.get("status"),
                "route_id": state.get("route_id"),
                "step": state.get("step"),
                "steps": [s.get("title") for s in state.get("steps") or []],
                "choices": state.get("choices") or {},
                "should_auto_start": state.get("should_auto_start"),
            }

        self._add(
            "get_onboarding_state",
            "查看首次启动环境引导向导的进度（未开始 / 进行中 / 已完成 / 已跳过）、已选路线与各组件选择。",
            {},
            get_onboarding_state,
        )

        def get_environment_report(args: dict[str, Any]) -> dict[str, Any]:
            detected = c.onboarding.detect(refresh=_bool(args.get("refresh"), False))
            return {
                "detected_at": detected.get("detected_at"),
                "hardware": detected.get("hardware"),
                "tools": [
                    {
                        "id": t.get("id"),
                        "name": t.get("name"),
                        "status": t.get("status"),
                        "role": t.get("role"),
                        "description": t.get("description"),
                        "path": t.get("path"),
                        "detail": t.get("detail"),
                    }
                    for t in detected.get("tools") or []
                ],
                "categories": detected.get("categories"),
                "totals": detected.get("totals"),
                "models": [
                    {
                        "name": m.get("name"),
                        "category": m.get("category"),
                        "role": m.get("role"),
                        "role_id": m.get("role_id"),
                        "description": m.get("description"),
                        "usage": m.get("usage"),
                        "size_gb": m.get("size_gb"),
                        "runtime": m.get("runtime"),
                        "status": m.get("status"),
                        "install_path": m.get("install_path"),
                        "standalone": m.get("standalone"),
                    }
                    for m in detected.get("models") or []
                ],
                "errors": detected.get("errors") or [],
            }

        self._add(
            "get_environment_report",
            "本机 AI 环境体检报告：硬件摘要、工具链就绪状态、已安装模型与配套组件清单，以及每个模型「是干什么用的」中文说明（role / description / usage）。",
            {"refresh": {"type": "boolean", "description": "true 表示重新扫描本机（忽略 20 秒缓存）"}},
            get_environment_report,
        )

        def list_onboarding_routes(args: dict[str, Any]) -> dict[str, Any]:
            detected = c.onboarding.detect(refresh=_bool(args.get("refresh"), False))
            routes = c.onboarding.routes(detected)
            result: dict[str, Any] = {
                "recommended": next((r.get("id") for r in routes if r.get("recommended")), None),
                "routes": [
                    {
                        "id": r.get("id"),
                        "name": r.get("name"),
                        "tagline": r.get("tagline"),
                        "description": r.get("description"),
                        "recommended": bool(r.get("recommended")),
                        "coverage": r.get("coverage"),
                        "components": [
                            {
                                "id": comp.get("id"),
                                "title": comp.get("title"),
                                "category": comp.get("category"),
                                "required": comp.get("required"),
                                "covered": comp.get("covered"),
                                "purpose": comp.get("purpose"),
                            }
                            for comp in r.get("components") or []
                        ],
                    }
                    for r in routes
                ],
            }
            route_id = args.get("route_id")
            if route_id:
                plan = c.onboarding.plan(str(route_id), detected=detected)
                result["plan"] = {
                    "route": plan.get("route"),
                    "totals": plan.get("totals"),
                    "warnings": plan.get("warnings") or [],
                    "components": [
                        {
                            "id": comp.get("id"),
                            "title": comp.get("title"),
                            "required": comp.get("required"),
                            "status": comp.get("status"),
                            "selected": (comp.get("selected") or {}).get("label"),
                            "note": comp.get("note"),
                            "options": [
                                {
                                    "key": opt.get("key"),
                                    "label": opt.get("label"),
                                    "kind": opt.get("kind"),
                                    "size_gb": opt.get("size_gb"),
                                    "usable": opt.get("usable"),
                                }
                                for opt in comp.get("options") or []
                            ],
                        }
                        for comp in plan.get("components") or []
                    ],
                }
            return result

        self._add(
            "list_onboarding_routes",
            "列出环境引导向导可选的路线（如 AI 漫剧全套 drama、文本与编程 text-coding、多媒体 media、轻量入门 light）及本机覆盖度；带 route_id 时同时返回该路线的组件挑选计划（本机已有的直接用，缺什么下载什么）。",
            {
                "route_id": {"type": "string", "description": "可选：同时返回该路线的组件计划"},
                "refresh": {"type": "boolean", "description": "true 表示重新扫描本机"},
            },
            list_onboarding_routes,
        )

        def deploy_onboarding_route(args: dict[str, Any]) -> dict[str, Any]:
            route_id = str(args["route_id"])
            component_id = args.get("component_id")
            c.onboarding.set_route(route_id)
            choices: dict[str, str] = {}
            for item in args.get("choices") or []:
                if isinstance(item, dict) and item.get("component") and item.get("option_key"):
                    comp = str(item["component"])
                    key = str(item["option_key"])
                    c.onboarding.set_choice(comp, key)
                    choices[comp] = key
            result = c.onboarding.deploy(route_id, component_id=str(component_id) if component_id else None)
            return {
                "route_id": route_id,
                "choices": choices,
                "created": [
                    {
                        "model_id": d.get("model_id"),
                        "deployment_id": d.get("deployment_id"),
                        "component": d.get("component_id"),
                        "title": d.get("component_title"),
                    }
                    for d in result.get("created") or []
                ],
                "skipped": result.get("skipped") or [],
                "errors": result.get("errors") or [],
            }

        self._add(
            "deploy_onboarding_route",
            "按环境引导路线提交缺失组件的部署任务（本机已有的组件会自动跳过；可用 choices 指定某组件选用哪个选项 key，如 local:<uid>、catalog:<model_id> 或 skip；component_id 只重试单个组件）。会写入引导状态并提交后台部署任务。",
            {
                "route_id": {"type": "string"},
                "component_id": {"type": "string", "description": "可选：只重试该组件（单行重试）"},
                "choices": {
                    "type": "array",
                    "description": "可选的组件选择列表：[{component, option_key}]",
                    "items": {
                        "type": "object",
                        "properties": {"component": {"type": "string"}, "option_key": {"type": "string"}},
                        "required": ["component", "option_key"],
                    },
                },
            },
            deploy_onboarding_route,
            required=["route_id"],
            write=True,
        )

        def list_onboarding_purposes(args: dict[str, Any]) -> dict[str, Any]:
            return {"purposes": c.onboarding.purposes()}

        self._add(
            "list_onboarding_purposes",
            "列出向导支持的全部用途（AI 漫剧全套、文本对话与编程、图像生成与编辑、视频生成、配音与字幕、3D 生成、轻量体验），含入口、配套工具与必需组件。",
            {},
            list_onboarding_purposes,
        )

        def set_onboarding_preferences(args: dict[str, Any]) -> dict[str, Any]:
            purpose_ids = [str(p) for p in (args.get("purposes") or args.get("purpose_ids") or [])]
            tier = args.get("tier")
            return {"state": c.onboarding.set_purposes(purpose_ids, tier)}

        self._add(
            "set_onboarding_preferences",
            "选择一个或多个向导用途（多选），可同时指定模型档位；同值重复调用不会重置已选组件或取消已有部署。",
            {
                "purposes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用途 id：drama / text_code / image / video / audio / 3d / light",
                },
                "tier": {
                    "type": "string",
                    "description": "档位 id：reuse / light / balanced / high / max；auto 或留空表示按硬件推荐",
                },
            },
            set_onboarding_preferences,
            required=["purposes"],
            write=True,
        )

        def set_onboarding_tier(args: dict[str, Any]) -> dict[str, Any]:
            return {"state": c.onboarding.set_tier(args.get("tier"))}

        self._add(
            "set_onboarding_tier",
            "设置模型档位（reuse 仅复用本机 / light 轻量 / balanced 均衡 / high 高性能 / max 极致）；auto 或留空跟随硬件推荐。",
            {"tier": {"type": "string"}},
            set_onboarding_tier,
            write=True,
        )

        def get_onboarding_plan(args: dict[str, Any]) -> dict[str, Any]:
            route_id = args.get("route_id")
            purpose_ids = args.get("purpose_ids")
            purpose_list = [str(p) for p in purpose_ids] if isinstance(purpose_ids, list) else None
            detected = c.onboarding.detect(refresh=True) if _bool(args.get("refresh"), False) else None
            return c.onboarding.plan(str(route_id) if route_id else None, detected=detected, purpose_ids=purpose_list)

        self._add(
            "get_onboarding_plan",
            "生成完整推荐计划：用途、档位、硬件、每个组件的本地/目录选项与兼容性、配套工具、依赖清单、复用/跳过项、校验状态与下一步入口。",
            {
                "route_id": {"type": "string", "description": "旧路线 id（与 purpose_ids 二选一）"},
                "purpose_ids": {"type": "array", "items": {"type": "string"}, "description": "用途 id 列表"},
                "refresh": {"type": "boolean", "description": "true = 忽略缓存重新扫描本机环境"},
            },
            get_onboarding_plan,
        )

        def save_onboarding_plan(args: dict[str, Any]) -> dict[str, Any]:
            return c.onboarding.save_plan()

        self._add(
            "save_onboarding_plan",
            "把当前用途、档位、组件选择与计划快照保存到本地（可离线导出/恢复）。",
            {},
            save_onboarding_plan,
            write=True,
        )

        def get_saved_onboarding_plan(args: dict[str, Any]) -> dict[str, Any]:
            return {"plan": c.onboarding.saved_plan()}

        self._add(
            "get_saved_onboarding_plan",
            "读取上次保存的计划快照（未保存时返回 null）。",
            {},
            get_saved_onboarding_plan,
        )

        def import_onboarding_plan(args: dict[str, Any]) -> dict[str, Any]:
            payload = args.get("payload")
            if not isinstance(payload, dict):
                raise OnboardingError("计划文件格式无效：payload 不是对象")
            return {"state": c.onboarding.import_plan(payload)}

        self._add(
            "import_onboarding_plan",
            "导入一份计划快照（用途、档位、组件选择），覆盖当前引导选择；格式非法时返回错误。",
            {"payload": {"type": "object", "description": "save_onboarding_plan 导出的计划对象"}},
            import_onboarding_plan,
            required=["payload"],
            write=True,
        )

        def restore_onboarding_plan(args: dict[str, Any]) -> dict[str, Any]:
            return {"state": c.onboarding.restore_plan()}

        self._add(
            "restore_onboarding_plan",
            "恢复上次保存的计划快照；从未保存过时返回错误。",
            {},
            restore_onboarding_plan,
            write=True,
        )

        def verify_onboarding(args: dict[str, Any]) -> dict[str, Any]:
            return c.onboarding.verify()

        self._add(
            "verify_onboarding",
            "逐项复检必需组件是否已安装（本地模型 / 已部署成功任务），返回每项就绪状态、原因与阻塞清单。",
            {},
            verify_onboarding,
        )

        def cancel_onboarding(args: dict[str, Any]) -> dict[str, Any]:
            return c.onboarding.cancel_deployments(args.get("component_id"))

        self._add(
            "cancel_onboarding",
            "取消向导里排队中 / 运行中 / 已暂停的部署任务（可按组件 id 过滤）。",
            {"component_id": {"type": "string"}},
            cancel_onboarding,
            write=True,
        )

        def pause_onboarding(args: dict[str, Any]) -> dict[str, Any]:
            return c.onboarding.pause_deployments(args.get("component_id"))

        self._add(
            "pause_onboarding",
            "暂停向导里排队中 / 运行中的部署任务（可按组件 id 过滤）。",
            {"component_id": {"type": "string"}},
            pause_onboarding,
            write=True,
        )

        def recheck_onboarding_tools(args: dict[str, Any]) -> dict[str, Any]:
            return c.onboarding.recheck_tools(args.get("tool_id"))

        self._add(
            "recheck_onboarding_tools",
            "重新检测本机工具链，返回新就绪的工具、仍缺失的工具以及更新后的计划。",
            {"tool_id": {"type": "string"}},
            recheck_onboarding_tools,
        )

        def complete_onboarding(args: dict[str, Any]) -> dict[str, Any]:
            force = _bool(args.get("force"), False)
            state = c.onboarding.complete(args.get("route_id"), force=force)
            return {"state": state, "completed_forced": bool(state.get("completed_forced"))}

        self._add(
            "complete_onboarding",
            "完成引导；存在未就绪必需项时默认报错并列出阻塞项，force=true 可跳过未完成项强制完成（写入 completed_forced）。",
            {
                "route_id": {"type": "string"},
                "force": {"type": "boolean", "description": "true = 跳过未完成项强制完成"},
            },
            complete_onboarding,
            write=True,
        )

        # ------------------------------------------------- external MCP servers
        def _short(text: Any, limit: int = 160) -> str:
            value = " ".join(str(text or "").split())
            return value if len(value) <= limit else value[:limit] + "…"

        def _compact_server(server: dict[str, Any], with_tools: bool = True) -> dict[str, Any]:
            probe = server.get("last_probe") or {}
            out: dict[str, Any] = {
                "id": server.get("id"),
                "name": server.get("name"),
                "status": server.get("status"),
                "enabled": server.get("enabled"),
                "transport": server.get("transport"),
                "url": server.get("url") or "",
                "command": server.get("command") or "",
                "tools_count": server.get("tools_count"),
                "last_probe": (
                    {
                        k: probe.get(k)
                        for k in (
                            "ok",
                            "at",
                            "error",
                            "server_name",
                            "server_version",
                            "transport",
                            "url",
                            "elapsed_ms",
                        )
                    }
                    if probe
                    else None
                ),
            }
            if with_tools:
                out["tools"] = [
                    {
                        "name": tool.get("name"),
                        "qualified_name": tool.get("qualified_name"),
                        "description": _short(tool.get("description")),
                        "blocked": bool(tool.get("blocked")),
                    }
                    for tool in server.get("tools") or []
                ]
            return out

        def list_external_mcp_servers(args: dict[str, Any]) -> dict[str, Any]:
            overview = c.external_mcp.overview()
            with_tools = _bool(args.get("include_tools"), True)
            return {
                "counts": overview.get("counts"),
                "servers": [_compact_server(s, with_tools) for s in overview.get("servers") or []],
                "ports": overview.get("ports"),
                "local_candidates": [
                    {
                        "id": x.get("id"),
                        "name": x.get("name"),
                        "url": x.get("url"),
                        "command": x.get("command"),
                        "args": x.get("args"),
                    }
                    for x in overview.get("local_candidates") or []
                ],
                "tool_prefix": overview.get("tool_prefix"),
            }

        self._add(
            "list_external_mcp_servers",
            "列出已登记的外部（上游）MCP 服务器（如 blender-mcp）的状态、端口、已探测到的工具清单与可发现的本机预设。",
            {"include_tools": {"type": "boolean", "description": "是否包含每个服务器的工具列表（默认 true）"}},
            list_external_mcp_servers,
        )

        def discover_external_mcp_servers(args: dict[str, Any]) -> dict[str, Any]:
            result = c.external_mcp.discover()
            probed: list[dict[str, Any]] = []
            if _bool(args.get("probe"), True):
                targets = [str(a.get("id")) for a in result.get("added") or []] + list(result.get("updated") or [])
                for sid in targets:
                    p = c.external_mcp.probe(sid)
                    probed.append(
                        {
                            "server_id": p.get("server_id"),
                            "ok": p.get("ok"),
                            "tools_count": p.get("tools_count"),
                            "transport": p.get("transport"),
                            "error": p.get("error"),
                        }
                    )
            return {"added": result.get("added"), "updated": result.get("updated"), "probed": probed}

        self._add(
            "discover_external_mcp_servers",
            "自动发现本机已安装的外部 MCP 服务器（目前识别 blender-mcp：HTTP 桥 127.0.0.1:8765/mcp，失败自动回退 stdio python -m blender_mcp；安装位置可用 LAH_BLENDER_MCP_DIR 指定），登记并探测可用工具。",
            {"probe": {"type": "boolean", "description": "发现后是否立即连接探测工具（默认 true）"}},
            discover_external_mcp_servers,
            write=True,
        )

        def probe_external_mcp_server(args: dict[str, Any]) -> dict[str, Any]:
            sid = str(args.get("server_id") or "").strip()
            if sid:
                p = c.external_mcp.probe(sid)
                return {
                    "server_id": p.get("server_id"),
                    "ok": p.get("ok"),
                    "transport": p.get("transport"),
                    "url": p.get("url"),
                    "server_name": p.get("server_name"),
                    "server_version": p.get("server_version"),
                    "protocol_version": p.get("protocol_version"),
                    "tools_count": p.get("tools_count"),
                    "tools_preview": p.get("tools_preview"),
                    "error": p.get("error"),
                    "elapsed_ms": p.get("elapsed_ms"),
                }
            results = c.external_mcp.probe_all()
            return {
                "results": [
                    {
                        "server_id": p.get("server_id"),
                        "ok": p.get("ok"),
                        "transport": p.get("transport"),
                        "tools_count": p.get("tools_count"),
                        "error": p.get("error"),
                    }
                    for p in results
                ]
            }

        self._add(
            "probe_external_mcp_server",
            "探测外部 MCP 服务器：建立连接（http / sse / stdio；auto 模式按 HTTP 桥 → stdio 顺序尝试）、initialize、tools/list 并缓存工具列表；省略 server_id 时探测全部已启用服务器。",
            {"server_id": {"type": "string", "description": "可选：只探测指定服务器"}},
            probe_external_mcp_server,
        )

        def add_external_mcp_server(args: dict[str, Any]) -> dict[str, Any]:
            payload = {
                "name": args.get("name"),
                "transport": args.get("transport") or "http",
                "url": args.get("url") or "",
                "command": args.get("command") or "",
                "args": args.get("args") or [],
                "env": args.get("env") or {},
                "cwd": args.get("cwd") or "",
                "enabled": True,
            }
            entry = c.external_mcp.add_server(payload)
            probed = None
            if _bool(args.get("probe"), True):
                p = c.external_mcp.probe(str(entry["id"]))
                probed = {
                    "ok": p.get("ok"),
                    "tools_count": p.get("tools_count"),
                    "transport": p.get("transport"),
                    "error": p.get("error"),
                }
            return {"server": _compact_server(entry, True), "probe": probed}

        self._add(
            "add_external_mcp_server",
            "登记一个外部 MCP 服务器：transport 可选 http（Streamable HTTP，如 http://127.0.0.1:8765/mcp）、sse（旧版 HTTP+SSE，如 http://127.0.0.1:8765/sse）、stdio（command + args，如 python -m blender_mcp）。",
            {
                "name": {"type": "string"},
                "transport": {"type": "string", "enum": ["http", "sse", "stdio", "auto"]},
                "url": {"type": "string"},
                "command": {"type": "string"},
                "args": {"type": "array", "items": {"type": "string"}},
                "env": {"type": "object"},
                "cwd": {"type": "string"},
                "probe": {"type": "boolean", "description": "登记后是否立即探测工具（默认 true）"},
            },
            add_external_mcp_server,
            required=["name"],
            write=True,
        )

        def remove_external_mcp_server(args: dict[str, Any]) -> dict[str, Any]:
            return dict(c.external_mcp.remove_server(str(args["server_id"])))

        self._add(
            "remove_external_mcp_server",
            "移除登记的外部 MCP 服务器（只删除登记记录，不会卸载或停止该外部程序）。",
            {"server_id": {"type": "string"}},
            remove_external_mcp_server,
            required=["server_id"],
            write=True,
        )

        def set_external_mcp_enabled(args: dict[str, Any]) -> dict[str, Any]:
            entry = c.external_mcp.set_enabled(str(args["server_id"]), _bool(args.get("enabled"), True))
            return _compact_server(entry, True)

        self._add(
            "set_external_mcp_enabled",
            "启用或停用已登记的外部 MCP 服务器（停用后其 ext__ 工具不再出现在工具列表与智能管家提示词中）。",
            {"server_id": {"type": "string"}, "enabled": {"type": "boolean"}},
            set_external_mcp_enabled,
            required=["server_id", "enabled"],
            write=True,
        )

        def call_external_mcp_tool(args: dict[str, Any]) -> dict[str, Any]:
            raw = args.get("arguments")
            if raw is not None and not isinstance(raw, dict):
                raise ToolError("arguments 必须是对象")
            return dict(c.external_mcp.call_tool(str(args["server_id"]), str(args["tool"]), raw or {}))

        self._add(
            "call_external_mcp_tool",
            "调用某个外部 MCP 服务器上的工具（例如 blender 的 get_scene_info / execute_blender_code / look）；也可以直接调用已暴露的 ext__<服务器>__<工具> 名称。",
            {"server_id": {"type": "string"}, "tool": {"type": "string"}, "arguments": {"type": "object"}},
            call_external_mcp_tool,
            required=["server_id", "tool"],
            write=True,
        )

        # ------------------------------------------- custom model endpoints
        def _endpoint_service() -> EndpointService:
            return EndpointService(c.paths)

        def _endpoint_view(service: EndpointService, endpoint_id: str) -> dict[str, Any]:
            try:
                return service.get_endpoint(endpoint_id)
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc

        def list_model_endpoints(args: dict[str, Any]) -> dict[str, Any]:
            return {"endpoints": _endpoint_service().list_endpoints()}

        self._add(
            "list_model_endpoints",
            "列出已登记的自定义模型服务端点（OpenAI 兼容 / Ollama），含名称、地址、协议、默认模型、启用状态与上次探测结果；不返回明文 API Key。",
            {},
            list_model_endpoints,
        )

        def probe_model_endpoint(args: dict[str, Any]) -> dict[str, Any]:
            service = _endpoint_service()
            endpoint_id = str(args["id"]).strip()
            try:
                probe = service.probe(endpoint_id)
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc
            return {"endpoint": _endpoint_view(service, endpoint_id), "probe": probe}

        self._add(
            "probe_model_endpoint",
            "探测指定模型端点：请求 /models 接口检查在线状态并刷新模型清单；停用的端点不会被探测。属于只读网络检查，不修改配置。",
            {"id": {"type": "string", "description": "端点 id"}},
            probe_model_endpoint,
            required=["id"],
        )

        def add_model_endpoint(args: dict[str, Any]) -> dict[str, Any]:
            payload = {
                "name": args.get("name"),
                "base_url": args.get("base_url"),
                "protocol": args.get("protocol") or "openai",
                "api_key": args.get("api_key"),
                "model": args.get("model") or "",
                "allow_remote": _bool(args.get("allow_remote"), False),
                "timeout_seconds": args.get("timeout_seconds", 5),
                "enabled": _bool(args.get("enabled"), True),
            }
            try:
                entry = _endpoint_service().add_endpoint(payload)
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc
            return {"endpoint": entry}

        self._add(
            "add_model_endpoint",
            "登记一个自定义模型服务端点（OpenAI 兼容或 Ollama）。默认只允许本机/局域网地址；公网主机必须显式 allow_remote=true。",
            {
                "name": {"type": "string", "description": "端点显示名"},
                "base_url": {"type": "string", "description": "服务地址，如 http://127.0.0.1:8081/v1"},
                "protocol": {"type": "string", "enum": ["openai", "ollama"]},
                "api_key": {"type": "string", "description": "可选 API Key，不会回显"},
                "model": {"type": "string", "description": "默认模型名，可留空"},
                "allow_remote": {"type": "boolean", "description": "是否允许连接公网主机（默认 false）"},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 60},
                "enabled": {"type": "boolean"},
            },
            add_model_endpoint,
            required=["name", "base_url"],
            write=True,
        )

        def remove_model_endpoint(args: dict[str, Any]) -> dict[str, Any]:
            try:
                return _endpoint_service().remove_endpoint(str(args["id"]))
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc

        self._add(
            "remove_model_endpoint",
            "移除登记的自定义模型端点（只删除登记记录，不影响远端服务）。",
            {"id": {"type": "string"}},
            remove_model_endpoint,
            required=["id"],
            write=True,
        )

        def set_model_endpoint_enabled(args: dict[str, Any]) -> dict[str, Any]:
            try:
                return _endpoint_service().set_enabled(str(args["id"]), _bool(args.get("enabled"), True))
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc

        self._add(
            "set_model_endpoint_enabled",
            "启用或停用已登记的自定义模型端点；停用后不会被探测，也不会出现在可用端点列表的在线状态中。",
            {"id": {"type": "string"}, "enabled": {"type": "boolean"}},
            set_model_endpoint_enabled,
            required=["id", "enabled"],
            write=True,
        )

        def import_model_endpoint_preset(args: dict[str, Any]) -> dict[str, Any]:
            raw = args.get("preset")
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ToolError(f"preset 不是合法 JSON：{exc}") from exc
            if not isinstance(raw, dict):
                raise ToolError("preset 必须是对象或 JSON 字符串")
            mode = str(args.get("mode") or "merge")
            try:
                return _endpoint_service().import_preset(raw, mode=mode, dry_run=_bool(args.get("dry_run"), False))
            except EndpointError as exc:
                raise ToolError(str(exc)) from exc

        self._add(
            "import_model_endpoint_preset",
            "从预设对象（或 JSON 字符串）导入端点配置：mode=merge 按 id/名称合并（缺密钥时保留现有密钥），mode=replace 替换整张端点表；dry_run=true 只校验不落盘。",
            {
                "preset": {"type": "object", "description": "预设对象，或 JSON 字符串"},
                "mode": {"type": "string", "enum": ["merge", "replace"]},
                "dry_run": {"type": "boolean"},
            },
            import_model_endpoint_preset,
            required=["preset"],
            write=True,
        )

        from local_ai_hub.lifecycle.services.drama_tools import register_drama_tools

        register_drama_tools(self)

        from local_ai_hub.lifecycle.services.online_tools import register_online_tools

        register_online_tools(self)
