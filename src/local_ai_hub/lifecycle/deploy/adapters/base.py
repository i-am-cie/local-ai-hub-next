"""Runtime adapter interface.

A runtime adapter implements the seven deployment stages plus lifecycle hooks.
Stage methods receive a :class:`DeployContext`, may log via ``ctx.log``, report
sub-stage progress through ``ctx.progress(percent, message)``, share data via
``ctx.stages_data`` and fill ``ctx.result`` with the deployment result.

Return value: ``{"detail": str, "skipped": bool (optional)}``.
Raise :class:`DeployError` for user-readable failures.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from local_ai_hub.lifecycle.deploy.context import DeployContext, DeployError


class RuntimeAdapter(ABC):
    id: str = "base"
    label: str = "Base"

    # ------------------------------------------------------------- stages
    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需预检"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需准备运行时"}

    def stage_download(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需下载"}

    def stage_configure(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需配置"}

    def stage_install_deps(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需安装依赖"}

    def stage_start_service(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需启动服务"}

    def stage_verify(self, ctx: DeployContext) -> dict[str, Any]:
        return {"skipped": True, "detail": "无需验证"}

    # ---------------------------------------------------------- lifecycle
    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        raise DeployError(f"{self.label} 运行时暂不支持启动操作")

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        raise DeployError(f"{self.label} 运行时暂不支持停止操作")

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        raise DeployError(f"{self.label} 运行时暂不支持卸载操作")

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        """Optionally return an updated status for a persisted record."""

        return None

    def logs(self, record: dict[str, Any], tail: int = 200) -> str:
        return ""