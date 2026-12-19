"""Unified tool registry shared by the MCP server and the NL assistant."""

from __future__ import annotations

from typing import Any, Callable

from local_ai_hub.lifecycle.deploy.context import DeployError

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
            "inputSchema": {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False},
            "write": write,
            "handler": handler,
        }

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"], "write": t["write"]}
            for t in self._tools.values()
        ]

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def execute(self, name: str, arguments: dict[str, Any] | None = None, allow_write: bool = True) -> Any:
        tool = self._tools.get(name)
        if not tool:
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
                    {"id": t["id"], "name": t["name"], "status": t["status"], "version": t.get("version"), "path": t.get("path"), "detail": t.get("detail")}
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

        self._add(
            "list_catalog_models",
            "列出平台模型库（47 个可选模型：官方模型 35 + 社区无审查 12）及当前硬件适配评级，可按品类/关键词/运行时/模型来源过滤，返回结果含 2026-12 社区口碑标记 community_pick、调研说明 community_note 以及已校验的国内社区直达链接 community_links（魔搭 / AtomGit / OpenCSG）。",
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

        self._add("get_settings", "读取平台当前设置（简单/复杂模式、功能开关、助手模型等）。", {}, get_settings)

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

        def start_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.start_model(str(args["uid"])))

        self._add("start_model", "启动已接入的模型服务（第三方模型会检查其端点是否在线）。", {"uid": {"type": "string"}}, start_model, required=["uid"], write=True)

        def stop_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.stop_model(str(args["uid"])))

        self._add("stop_model", "停止已部署的模型服务（第三方模型仅更新接入状态）。", {"uid": {"type": "string"}}, stop_model, required=["uid"], write=True)

        def restart_model(args: dict[str, Any]) -> dict[str, Any]:
            return _model_brief(c.engine.restart_model(str(args["uid"])))

        self._add("restart_model", "重启已部署的模型服务。", {"uid": {"type": "string"}}, restart_model, required=["uid"], write=True)

        def enter_comfyui(args: dict[str, Any]) -> dict[str, Any]:
            return c.workbench.enter_comfyui()

        self._add(
            "enter_comfyui",
            "进入本机 ComfyUI 进行 AI 漫剧创作：若 ComfyUI 未运行则自动启动，返回可在浏览器打开的访问地址。",
            {},
            enter_comfyui,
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
            "切换界面与功能模式：simple（默认极简）或 complex（高级功能开关可用）。",
            {"mode": {"type": "string", "enum": ["simple", "complex"]}},
            set_mode,
            required=["mode"],
            write=True,
        )

        def set_settings(args: dict[str, Any]) -> dict[str, Any]:
            patch = args.get("patch")
            if not isinstance(patch, dict):
                raise ToolError("patch 必须是对象，例如 {\"features\":{\"nl_control\":true}}")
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
            return {"text": result.get("text"), "metrics": result.get("metrics"), "generation_id": result.get("generation_id")}

        self._add(
            "chat_with_model",
            "用指定的本地文本模型（Ollama 运行时）完成一次对话。",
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