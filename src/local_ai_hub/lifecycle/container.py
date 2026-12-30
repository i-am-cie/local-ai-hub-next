"""Application container: wires services together and provides facade helpers."""

from __future__ import annotations

import contextlib
import threading
from typing import Any

from local_ai_hub.benchmark import model_specs
from local_ai_hub.drama import DramaService
from local_ai_hub.lifecycle.services.ai_3d import Ai3dService
from local_ai_hub.lifecycle.config import AppPaths, get_paths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.hardware import HardwareDetector, HardwareSnapshot, pick_data_disk
from local_ai_hub.lifecycle.core.recommender import Recommender
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.core.toolchain import detect_toolchain, toolchain_advice
from local_ai_hub.lifecycle.deploy.adapters import RuntimeAdapter
from local_ai_hub.lifecycle.deploy.engine import DeploymentEngine
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import CommandRunner
from local_ai_hub.lifecycle.services.agent_mode import AgentModeService
from local_ai_hub.cloud import CloudService
from local_ai_hub.lifecycle.services.assistant import AssistantService
from local_ai_hub.lifecycle.services.coding_tools import CodingToolsService
from local_ai_hub.lifecycle.services.community import CommunityService
from local_ai_hub.lifecycle.services.discovery import DiscoveryService
from local_ai_hub.lifecycle.services.external_mcp import ExternalMcpService
from local_ai_hub.lifecycle.services.mcp import McpServer
from local_ai_hub.lifecycle.services.onboarding import OnboardingService
from local_ai_hub.lifecycle.services.open_webui import OpenWebUiService
from local_ai_hub.lifecycle.services.settings_service import SettingsService
from local_ai_hub.lifecycle.services.skill_registry import SkillRegistryService
from local_ai_hub.lifecycle.services.storage import StorageService
from local_ai_hub.lifecycle.services.tools import ToolRegistry
from local_ai_hub.lifecycle.services.workbench import WorkbenchService
from local_ai_hub.lifecycle.services.works import WorksService


class AppContainer:
    """Holds singletons for one application instance (thread-safe lazy helpers)."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        *,
        settings: SettingsService | None = None,
        catalog: ModelCatalog | None = None,
        store: ModelStore | None = None,
        hardware: HardwareDetector | None = None,
        recommender: Recommender | None = None,
        skills: SkillRegistryService | None = None,
        engine: DeploymentEngine | None = None,
        adapters: dict[str, RuntimeAdapter] | None = None,
        runner: CommandRunner | None = None,
        pm: ProcessManager | None = None,
    ):
        self.paths = paths or get_paths()
        self.paths.ensure_runtime_dirs()
        self.settings = settings or SettingsService(self.paths.settings_file)
        self.catalog = catalog or ModelCatalog(self.paths.catalog_file)
        self.store = store or ModelStore(self.paths.db_path)
        self.hardware = hardware or HardwareDetector()
        self.recommender = recommender or Recommender(self.catalog, self.paths)
        self.skills = skills or SkillRegistryService(self.paths)
        self.engine = engine or DeploymentEngine(
            self.store,
            self.paths,
            self.catalog,
            self.settings,
            adapters=adapters,
            runner=runner,
            pm=pm,
        )
        self._lock = threading.RLock()
        self._plan: dict[str, Any] | None = None
        self.discovery = DiscoveryService(self.paths, self.store, self.settings)
        self.workbench = WorkbenchService(self.paths, self.store, self.settings, self.catalog)
        self.works = WorksService(self)
        self.community = CommunityService(self)
        self.storage = StorageService(self.paths, self)
        self.coding_tools = CodingToolsService(self.paths, self.store, self.settings)
        self.external_mcp = ExternalMcpService(self.paths, self.settings)
        self.open_webui = OpenWebUiService(self)
        self.ai_3d = Ai3dService(self)
        self.drama = DramaService(self)
        self.tools = ToolRegistry(self)
        self.mcp = McpServer(self, registry=self.tools)
        self.assistant = AssistantService(self)
        self.agent_mode = AgentModeService(self)
        self.onboarding = OnboardingService(self)
        self.cloud = CloudService(self)
        self._feedback: Any | None = None

    # ------------------------------------------------------------ feedback
    @property
    def feedback(self) -> Any:
        """Feedback center service (v0.22.0). Shares the core data dir when known."""

        if self._feedback is None:
            from local_ai_hub.feedback.service import FeedbackService

            data_dir = getattr(self, "core_data_dir", None) or self.paths.data_dir
            self._feedback = FeedbackService(data_dir, environment_provider=self._feedback_environment)
        return self._feedback

    @feedback.setter
    def feedback(self, value: Any) -> None:
        self._feedback = value

    def _feedback_environment(self) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        try:
            mode = str(self.settings.get().get("mode") or "")
            if mode:
                summary["mode"] = mode
        except Exception:  # noqa: BLE001 - environment summary must never fail feedback
            pass
        try:
            snap = self.hardware.snapshot()
            data = snap.to_dict() if hasattr(snap, "to_dict") else {}
        except Exception:  # noqa: BLE001
            return summary
        if not isinstance(data, dict):
            return summary
        gpus = data.get("gpus")
        primary = gpus[0] if isinstance(gpus, list) and gpus and isinstance(gpus[0], dict) else {}
        if primary:
            name = str(primary.get("name") or "").strip()
            if name:
                summary["gpu"] = name
            vram = primary.get("vram_gb") or primary.get("vram_total_gb")
            if isinstance(vram, (int, float)) and not isinstance(vram, bool):
                summary["vram_gb"] = round(float(vram), 1)
        memory = data.get("memory") if isinstance(data.get("memory"), dict) else {}
        ram = memory.get("total_gb")
        if isinstance(ram, (int, float)) and not isinstance(ram, bool):
            summary["ram_gb"] = round(float(ram), 1)
        cpu = data.get("cpu") if isinstance(data.get("cpu"), dict) else {}
        cpu_name = str(cpu.get("name") or "").strip()
        if cpu_name:
            summary["cpu"] = cpu_name
        return summary

    # ----------------------------------------------------------- hardware
    def snapshot(self, refresh: bool = False) -> HardwareSnapshot:
        return self.hardware.detect(refresh=refresh)

    def toolchain(self, refresh: bool = False) -> list[dict[str, Any]]:
        hw = self.snapshot(refresh=refresh)
        extra = (self.settings.get().get("scan") or {}).get("extra_roots") or []
        return detect_toolchain(hw, self.paths, extra)

    def hardware_bundle(self, refresh: bool = False) -> dict[str, Any]:
        hw = self.snapshot(refresh=refresh)
        extra = (self.settings.get().get("scan") or {}).get("extra_roots") or []
        toolchain = detect_toolchain(hw, self.paths, extra)
        data_disk = pick_data_disk(hw.disks, self.paths.data_dir)
        return {
            "hardware": hw.to_dict(),
            "toolchain": toolchain,
            "toolchain_advice": toolchain_advice(toolchain),
            "data_disk": data_disk,
            "data_dir": str(self.paths.data_dir),
        }

    # --------------------------------------------------------------- plan
    def plan(self, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if not refresh and self._plan is not None:
                return self._plan
            hw = self.snapshot(refresh=refresh)
            extra = (self.settings.get().get("scan") or {}).get("extra_roots") or []
            toolchain = detect_toolchain(hw, self.paths, extra)
            plan = self.recommender.build_plan(hw, toolchain, persist=True)
            self._plan = plan
            return plan

    def invalidate_plan(self) -> None:
        with self._lock:
            self._plan = None

    # ------------------------------------------------------------- catalog
    def catalog_payload(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        source_type: str | None = None,
        refresh_hw: bool = False,
    ) -> dict[str, Any]:
        hw = self.snapshot(refresh=refresh_hw)
        data_disk = pick_data_disk(hw.disks, self.paths.data_dir)
        disk_free = float((data_disk or {}).get("free_gb") or 0.0)
        fits = self.recommender.fit_map(hw, disk_free)
        models = self.catalog.models(category=category, query=query, runtime=runtime, source_type=source_type)
        show_infeasible = bool(self.settings.get().get("features", {}).get("show_infeasible_models", True))
        if not show_infeasible:
            models = [m for m in models if fits.get(m["id"], {}).get("usable", True)]
        enriched = []
        for m in models:
            item = dict(m)
            item["fit"] = fits.get(m["id"], {})
            item["specs"] = model_specs(m)
            enriched.append(item)
        return {
            "categories": self.catalog.categories(),
            "source_types": self.catalog.source_types(),
            "models": enriched,
            "total": len(enriched),
            "stats": self.catalog.stats(),
            "fits": fits,
            "hardware_tier": hw.tier,
            "hardware_tier_label": str(((hw.personalized or {}).get("tier") or {}).get("label") or hw.tier_label),
            "personalized": hw.personalized,
            "detected_line": hw.detected_line,
            "selection_summary": self.catalog.data.get("selection_summary") or "",
            "research_checked_at": self.catalog.data.get("research_checked_at") or "",
            "research_sources": self.catalog.data.get("research_sources") or [],
            "community_platforms": self.catalog.community_platforms(),
        }

    # ------------------------------------------------------------ overview
    def overview(self, refresh: bool = False) -> dict[str, Any]:
        bundle = self.hardware_bundle(refresh=refresh)
        hw: HardwareSnapshot = self.snapshot(refresh=refresh)
        plan = self.plan(refresh=refresh)
        model_stats = self.engine.model_stats()
        deployments = self.engine.list_deployments(limit=8)
        active = [d for d in deployments if d.get("status") in {"queued", "running"}]
        primaries = []
        for cat in plan.get("categories", []):
            if cat.get("primary"):
                primaries.append(
                    {
                        "category": cat["category"],
                        "name": cat["name"],
                        "model": cat["primary"]["model"],
                        "fit": cat["primary"]["fit"],
                        "fit_label": cat["primary"]["fit_label"],
                        "score": cat["primary"]["score"],
                        "reasons": cat["primary"]["reasons"],
                    }
                )
        return {
            "hardware": bundle["hardware"],
            "toolchain": bundle["toolchain"],
            "data_disk": bundle["data_disk"],
            "plan_summary": {
                "plan_id": plan["plan_id"],
                "summary": plan["summary"],
                "estimated_total_download_gb": plan["estimated_total_download_gb"],
                "estimated_minutes": plan["estimated_minutes"],
                "warnings": plan["warnings"],
                "primaries": primaries,
            },
            "models": model_stats,
            "active_deployments": active,
            "recent_deployments": deployments[:5],
            "settings": self.settings.describe(),
            "catalog_stats": self.catalog.stats(),
            "skills_count": len(self.skills.list_skills()),
            "mode": self.settings.get().get("mode"),
            "tier": hw.tier,
            "tier_label": hw.tier_label,
            "personalized": hw.personalized,
            "detected_line": hw.detected_line,
        }

    def close(self) -> None:
        # 关闭顺序：先停部署引擎（等待 worker 落终态、回收托管子进程），
        # 确认没有后台写入后再关闭持久化存储；存储关闭失败不阻断退出。
        try:
            with contextlib.suppress(Exception):
                self.open_webui.close()
            self.engine.shutdown()
        finally:
            with contextlib.suppress(Exception):
                self.store.close()


_container: AppContainer | None = None
_container_lock = threading.Lock()


def get_container() -> AppContainer:
    global _container
    with _container_lock:
        if _container is None:
            _container = AppContainer()
        return _container


def set_container(container: AppContainer | None) -> None:
    global _container
    with _container_lock:
        _container = container


def reset_container() -> None:
    global _container
    with _container_lock:
        if _container is not None:
            _container.close()
        _container = None
