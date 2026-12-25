"""MCP tool registration for online catalog sync and app self-updates.

Registered at the end of :meth:`ToolRegistry._register_all` (after drama
tools). Read tools probe status; write tools are flagged ``write=True`` so the
existing MCP write-access gate (``mcp_write_access``) blocks them in read-only
mode. ``install_app_update`` additionally requires ``confirm=true`` and refuses
unverified packages unless ``allow_unverified=true``.
"""

from __future__ import annotations

from typing import Any

from local_ai_hub.lifecycle.services.tools import ToolError


def _core_data_dir(container: Any) -> Any:
    paths = getattr(container, "paths", None)
    data_dir = getattr(paths, "data_dir", None)
    if data_dir is None:
        return None
    # Lifecycle data lives in ``<core data dir>/lifecycle`` (see lifecycle_bridge).
    if getattr(data_dir, "name", "") == "lifecycle":
        return data_dir.parent
    return data_dir


def _hub(registry: Any) -> Any:
    container = registry.c
    hub = getattr(container, "hub", None) or getattr(container, "online_hub", None)
    if hub is not None:
        return hub
    data_dir = _core_data_dir(container)
    if data_dir is None:
        raise ToolError("在线更新不可用：缺少数据目录")
    from local_ai_hub.config import AppPaths
    from local_ai_hub.service import HubService

    hub = HubService(paths=AppPaths.resolve(data_dir=data_dir), auto_scan=False, background_sync=False)
    container.online_hub = hub
    return hub


def _call(registry: Any, method: str, *args: Any, **kwargs: Any) -> Any:
    hub = _hub(registry)
    try:
        return getattr(hub, method)(*args, **kwargs)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - surface update errors as MCP tool errors
        raise ToolError(str(exc)) from exc


def register_online_tools(registry: Any) -> None:
    """Register online catalog / app-update MCP tools onto ``registry``."""

    # ------------------------------------------------------------- read tools
    def get_online_update_status(args: dict[str, Any]) -> dict[str, Any]:
        del args
        hub = _hub(registry)
        return {"catalog": hub.sync_status(), "app_update": hub.app_update_status()}

    registry._add(
        "get_online_update_status",
        "查询模型目录在线更新状态（当前来源、优先/回退源、GitHub 源配置、最近同步与变更摘要、轮询状态）以及软件本体更新状态（当前版本、最近检查/下载结果）。",
        {},
        get_online_update_status,
    )

    def test_catalog_source(args: dict[str, Any]) -> dict[str, Any]:
        source = str(args.get("source") or "auto")
        return _call(registry, "test_catalog_source", source)

    registry._add(
        "test_catalog_source",
        "测试模型目录源连接（supabase / github / auto），只拉取并校验不写入本地目录；返回远端版本、模型数与耗时。",
        {"source": {"type": "string", "enum": ["auto", "supabase", "github"]}},
        test_catalog_source,
    )

    def check_app_update(args: dict[str, Any]) -> dict[str, Any]:
        source = str(args.get("source") or "auto")
        sources = [source] if source != "auto" else None
        return _call(registry, "check_app_update", sources)

    registry._add(
        "check_app_update",
        "检查 Local AI Hub 软件本体更新：优先验证签名 latest.json，失败时回退 Supabase app_release 与 GitHub Releases，返回最新可用版本、来源、更新说明、发布时间、下载大小与 SHA-256 状态（本地版本高于远端不算可更新）。",
        {"source": {"type": "string", "enum": ["auto", "supabase", "github"]}},
        check_app_update,
    )

    # ------------------------------------------------------------ write tools
    def sync_catalog_now(args: dict[str, Any]) -> dict[str, Any]:
        force = bool(args.get("force", False))
        source = str(args.get("source") or "auto")
        return _call(registry, "sync_catalog", force=force, source=None if source == "auto" else source)

    registry._add(
        "sync_catalog_now",
        "立即同步模型目录：按优先源（supabase / github）拉取并回退到另一已配置源；force=true 时同版本也强制覆盖（仍禁止回滚到旧版本）。",
        {
            "force": {"type": "boolean"},
            "source": {"type": "string", "enum": ["auto", "supabase", "github"]},
        },
        sync_catalog_now,
        write=True,
    )

    def update_online_settings(args: dict[str, Any]) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        for key in ("priority", "fallback", "poll_minutes", "auto_sync"):
            if key in args and args[key] is not None:
                patch[key] = args[key]
        for key in ("github", "app_update"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, dict):
                    raise ToolError(f"{key} 必须是对象")
                patch[key] = value
        if not patch:
            raise ToolError("未提供任何要更新的在线更新配置字段")
        return _call(registry, "update_online_config", patch)

    registry._add(
        "update_online_settings",
        "保存在线更新配置：priority（supabase|github）、fallback、poll_minutes（0 关闭轮询）、github{enabled,repo,branch,path,raw_url,release_asset,timeout_seconds}、app_update{auto_check,use_supabase,use_github,repo,table,channel,timeout_seconds}；保存后立即按新配置重配轮询。",
        {
            "priority": {"type": "string", "enum": ["supabase", "github"]},
            "fallback": {"type": "boolean"},
            "poll_minutes": {"type": "integer", "minimum": 0, "maximum": 1440},
            "auto_sync": {"type": "boolean"},
            "github": {
                "type": "object",
                "description": "GitHub 目录源配置：enabled/repo/branch/path/raw_url/release_asset/timeout_seconds",
            },
            "app_update": {
                "type": "object",
                "description": "软件更新检查配置：auto_check/use_supabase/use_github/repo/table/channel",
            },
        },
        update_online_settings,
        write=True,
    )

    def download_app_update(args: dict[str, Any]) -> dict[str, Any]:
        output_dir = args.get("output_dir")
        if output_dir is not None and not isinstance(output_dir, str):
            raise ToolError("output_dir 必须是字符串")
        return _call(registry, "download_app_update", output_dir=output_dir or None)

    registry._add(
        "download_app_update",
        "下载已检查到的软件更新包到 <data-dir>/updates（或指定 output_dir）：仅允许 https，若远端提供 SHA-256 则强制校验通过后才保存，失败会删除临时文件且不影响当前版本。",
        {"output_dir": {"type": "string", "description": "可选保存目录（默认 <data-dir>/updates）"}},
        download_app_update,
        write=True,
    )

    def install_app_update(args: dict[str, Any]) -> dict[str, Any]:
        confirm = bool(args.get("confirm", False))
        allow_unverified = bool(args.get("allow_unverified", False))
        launch = bool(args.get("launch", True))
        return _call(
            registry,
            "install_app_update",
            confirm=confirm,
            allow_unverified=allow_unverified,
            launch=launch,
        )

    registry._add(
        "install_app_update",
        "安排安装已下载的更新包（仅 Windows 打包版 EXE）：必须显式传 confirm=true；若远端未提供 SHA-256 还需 allow_unverified=true。只生成并启动退出后执行的替换脚本（先备份当前 EXE，再替换并重启），不会静默覆盖运行中的 EXE。",
        {
            "confirm": {"type": "boolean", "description": "必须为 true：用户已确认替换当前版本"},
            "allow_unverified": {"type": "boolean", "description": "远端无 SHA-256 时显式允许未校验安装"},
            "launch": {"type": "boolean", "description": "是否立即启动替换脚本（默认 true）"},
        },
        install_app_update,
        required=["confirm"],
        write=True,
    )


__all__ = ["register_online_tools"]
