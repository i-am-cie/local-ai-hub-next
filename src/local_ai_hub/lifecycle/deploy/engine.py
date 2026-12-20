"""Staged deployment pipeline and model lifecycle orchestration."""

from __future__ import annotations

import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.deploy.adapters import RuntimeAdapter, default_adapters
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import CommandRunner, http_ok
from local_ai_hub.lifecycle.services.settings_service import SettingsService

STAGE_DEFS: list[tuple[str, str]] = [
    ("preflight", "环境预检"),
    ("prepare_runtime", "准备运行时"),
    ("download", "下载模型"),
    ("configure", "配置与扩展"),
    ("install_deps", "安装依赖"),
    ("start_service", "启动服务"),
    ("verify", "服务验证"),
]


class DeploymentConflict(DeployError):
    """Raised when a deployment cannot be started (already running / installed)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stage_templates() -> list[dict[str, Any]]:
    return [
        {"id": sid, "title": title, "status": "pending", "detail": "", "started_at": None, "finished_at": None}
        for sid, title in STAGE_DEFS
    ]


class DeploymentEngine:
    def __init__(
        self,
        store: ModelStore,
        paths: AppPaths,
        catalog: ModelCatalog,
        settings: SettingsService,
        adapters: dict[str, RuntimeAdapter] | None = None,
        runner: CommandRunner | None = None,
        pm: ProcessManager | None = None,
        max_workers: int = 2,
    ):
        self.store = store
        self.paths = paths
        self.catalog = catalog
        self.settings = settings
        self.adapters: dict[str, RuntimeAdapter] = adapters or default_adapters()
        self.runner = runner or CommandRunner()
        self.pm = pm or ProcessManager()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="deploy")
        self._lock = threading.RLock()
        self._active: dict[str, dict[str, Any]] = {}
        self._log_lock = threading.Lock()

    # ------------------------------------------------------------ logging
    def _append_log(self, deployment_id: str, message: str) -> None:
        path = self.paths.logs_dir / f"deploy-{deployment_id}.log"
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}\n"
        with self._log_lock:
            try:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass

    # ------------------------------------------------------------- submit
    def submit(self, model_id: str, runtime: str | None = None, options: dict[str, Any] | None = None) -> dict[str, Any]:
        model = self.catalog.require(model_id)
        runtime = runtime or model.get("runtime")
        if runtime not in self.adapters:
            raise DeployError(f"不支持的运行时：{runtime}")
        if runtime not in (model.get("deploy") or {}):
            raise DeployError(f"模型 {model_id} 未提供 {runtime} 的部署配置")
        options = dict(options or {})

        with self._lock:
            for dep_id, info in self._active.items():
                if info["model_id"] == model_id:
                    raise DeploymentConflict(f"模型 {model_id} 正在部署中（{dep_id}）")
            uid = f"managed:{model_id}"
            existing = self.store.get_model(uid)
            if existing and not options.get("force"):
                raise DeploymentConflict(f"模型 {model_id} 已部署（状态：{existing['status']}），如需重新部署请传入 force=true")

            dep_id = f"dep-{uuid.uuid4().hex[:8]}"
            log_path = self.paths.logs_dir / f"deploy-{dep_id}.log"
            title = f"部署 {model['name']}"
            record = self.store.create_deployment(
                {
                    "id": dep_id,
                    "model_id": model_id,
                    "model_name": model["name"],
                    "category": model["category"],
                    "runtime": runtime,
                    "status": "queued",
                    "progress": 0,
                    "current_stage": None,
                    "stages": _stage_templates(),
                    "options": options,
                    "log_path": str(log_path),
                }
            )
            cancel_event = threading.Event()
            self._active[dep_id] = {
                "event": cancel_event,
                "model_id": model_id,
                "thread": None,
                "started": time.time(),
                "paused": False,
            }

        ctx = DeployContext(
            deployment_id=dep_id,
            model=model,
            paths=self.paths,
            settings=self.settings.get(),
            options=options,
            runner=self.runner,
            pm=self.pm,
            log=lambda msg: self._append_log(dep_id, str(msg)),
            progress=lambda pct, message=None: self._update_progress(dep_id, pct, message),
            cancel_event=cancel_event,
        )
        future = self._pool.submit(self._execute, dep_id, ctx, model, runtime)
        with self._lock:
            if dep_id in self._active:
                self._active[dep_id]["thread"] = future
        return self.store.get_deployment(dep_id) or record

    def _update_progress(self, deployment_id: str, pct: int, message: str | None = None) -> None:
        pct = max(0, min(100, int(pct)))
        fields: dict[str, Any] = {"progress": pct}
        self.store.update_deployment(deployment_id, **fields)
        if message:
            self._append_log(deployment_id, f"… {message}")

    # ------------------------------------------------------------ execute
    def _execute(self, dep_id: str, ctx: DeployContext, model: dict[str, Any], runtime: str) -> None:
        adapter = self.adapters[runtime]
        stages = _stage_templates()
        status = "running"

        def persist(**fields: Any) -> None:
            self.store.update_deployment(dep_id, **fields)

        persist(status="running", started_at=None, current_stage=STAGE_DEFS[0][0])
        self._append_log(dep_id, f"开始部署：{model['name']}（{model['id']}）· 运行时 {adapter.label}")
        preflight_error = self._disk_preflight_error(model, ctx.options)
        if preflight_error:
            stages[0]["status"] = "failed"
            stages[0]["detail"] = preflight_error
            stages[0]["started_at"] = _now()
            stages[0]["finished_at"] = _now()
            self._append_log(dep_id, f"✗ {STAGE_DEFS[0][1]} 失败：{preflight_error}")
            with self._lock:
                self._active.pop(dep_id, None)
            persist(
                status="failed",
                stages=stages,
                finished_at=_now(),
                error=preflight_error,
                current_stage=None,
                progress=0,
            )
            return

        failed = False
        cancelled = False
        for index, (stage_id, stage_title) in enumerate(STAGE_DEFS):
            stage = stages[index]
            if ctx.cancel_event.is_set():
                # The cancel arrived between two stages: mark the stage we were
                # about to start as cancelled so the final snapshot is accurate.
                stage["status"] = "cancelled"
                stage["detail"] = "已取消"
                stage["finished_at"] = _now()
                self._append_log(dep_id, f"■ {stage_title}：已取消")
                cancelled = True
                break
            stage["status"] = "running"
            stage["started_at"] = _now()
            persist(stages=stages, current_stage=stage_id, progress=max(self._current_progress(dep_id), int(index / len(STAGE_DEFS) * 100)))
            self._append_log(dep_id, f"▶ [{index + 1}/{len(STAGE_DEFS)}] {stage_title}")
            try:
                method = getattr(adapter, f"stage_{stage_id}")
                result = method(ctx) or {}
                ctx.flush_stream() if hasattr(ctx, "flush_stream") else None
                if result.get("skipped"):
                    stage["status"] = "skipped"
                    stage["detail"] = str(result.get("detail") or "已跳过")
                    self._append_log(dep_id, f"– {stage_title}：{stage['detail']}")
                else:
                    stage["status"] = "succeeded"
                    stage["detail"] = str(result.get("detail") or "完成")
                    self._append_log(dep_id, f"✓ {stage_title}：{stage['detail']}")
                stage["finished_at"] = _now()
                min_progress = int((index + 1) / len(STAGE_DEFS) * 100)
                persist(stages=stages, progress=max(self._current_progress(dep_id), min_progress))
            except DeployCancelled as exc:
                stage["status"] = "cancelled"
                stage["detail"] = str(exc)
                stage["finished_at"] = _now()
                cancelled = True
                self._append_log(dep_id, f"■ {stage_title}：已取消")
                break
            except Exception as exc:  # noqa: BLE001 - every failure becomes a readable stage error
                stage["status"] = "failed"
                stage["detail"] = str(exc) or exc.__class__.__name__
                stage["finished_at"] = _now()
                failed = True
                self._append_log(dep_id, f"✗ {stage_title} 失败：{stage['detail']}")
                self._append_log(dep_id, traceback.format_exc(limit=4))
                break

        finished = _now()
        with self._lock:
            info = self._active.get(dep_id) or {}
        paused = bool(info.get("paused"))
        # Leave the active map *before* writing the terminal status so a reader
        # that observes the final state can no longer cancel a finished job.
        with self._lock:
            self._active.pop(dep_id, None)
        if cancelled and paused:
            self._append_log(dep_id, "部署已暂停，已下载的临时文件（.part）保留，可点击继续从断点恢复")
            persist(status="paused", stages=stages, finished_at=finished, current_stage=None)
        elif cancelled:
            self._append_log(dep_id, "部署已取消，已完成的步骤予以保留（支持断点续传/重试）")
            persist(status="cancelled", stages=stages, finished_at=finished, current_stage=None)
        elif failed:
            error = next((s["detail"] for s in stages if s["status"] == "failed"), "部署失败")
            # Log before flipping the status so readers that wait for the final
            # status always find the closing log line already written.
            self._append_log(dep_id, f"部署失败：{error}")
            persist(status="failed", stages=stages, finished_at=finished, error=error, current_stage=None)
        else:
            try:
                result = self._register_success(dep_id, ctx, model, runtime)
                self._append_log(dep_id, f"部署成功：{model['name']} 已加入统一模型库（{result.get('model_uid')}）")
                persist(status="succeeded", progress=100, stages=stages, finished_at=finished, result=result, current_stage=None)
            except Exception as exc:  # noqa: BLE001
                self._append_log(dep_id, f"部署收尾登记失败：{exc}")
                persist(status="failed", stages=stages, finished_at=finished, error=str(exc), current_stage=None)

    def _current_progress(self, dep_id: str) -> int:
        dep = self.store.get_deployment(dep_id)
        return int(dep.get("progress") or 0) if dep else 0

    def _register_success(self, dep_id: str, ctx: DeployContext, model: dict[str, Any], runtime: str) -> dict[str, Any]:
        uid = f"managed:{model['id']}"
        existing = self.store.get_model(uid)
        prior_meta = (existing or {}).get("metadata") or {}
        result = dict(ctx.result)
        endpoint = result.get("endpoint")
        port = result.get("port")
        pid = result.get("owned_pid")
        install_path = (
            result.get("comfyui_root")
            or (str(Path(result["model_dir"]).parent) if result.get("model_dir") else None)
            or str(self.paths.work_dir / dep_id)
        )
        metadata = {
            **prior_meta,
            "deployment_id": dep_id,
            "comfyui_root": result.get("comfyui_root"),
            "comfyui_python": result.get("comfyui_python"),
            "owned_pid": result.get("owned_pid"),
            "installed_files": result.get("installed_files") or prior_meta.get("installed_files") or [],
            "workflow": result.get("workflow"),
            "needs_workflow_template": result.get("needs_workflow_template", False),
            "venv_dir": result.get("venv_dir"),
            "model_dir": result.get("model_dir"),
            "weights_dir": result.get("weights_dir"),
            "venv_py": result.get("venv_py"),
            "workbench_type": (model.get("workbench") or {}).get("type"),
            "capabilities": model.get("capabilities"),
            "source_type": self.catalog.model_source(model),
            "uncensored": bool(model.get("uncensored")),
        }
        runtime_model = (
            result.get("runtime_model")
            or ((model.get("deploy") or {}).get(runtime) or {}).get("model")
            or ((model.get("deploy") or {}).get(runtime) or {}).get("workflow")
        )
        self.store.upsert_model(
            {
                "uid": uid,
                "model_id": model["id"],
                "name": model["name"],
                "category": model["category"],
                "source": "managed",
                "runtime": runtime,
                "runtime_model": runtime_model,
                "status": "running" if endpoint else "stopped",
                "endpoint": endpoint,
                "port": int(port) if port else None,
                "pid": int(pid) if pid else None,
                "install_path": install_path,
                "size_gb": model.get("size_gb"),
                "metadata": metadata,
            }
        )
        result["model_uid"] = uid
        return result

    # --------------------------------------------------------- query / cancel
    def get_deployment(self, dep_id: str) -> dict[str, Any]:
        dep = self.store.get_deployment(dep_id)
        if not dep:
            raise KeyError(f"部署记录不存在：{dep_id}")
        return dep

    def list_deployments(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.list_deployments(limit=limit)

    def _disk_preflight_error(self, model: dict[str, Any], options: dict[str, Any] | None) -> str | None:
        """Refuse to start a large download when the target disk is too full."""

        if (options or {}).get("skip_disk_check"):
            return None
        size = float(model.get("size_gb") or 0.0)
        if size <= 0:
            return None
        required = round(size * 1.05 + 2.0, 2)
        try:
            usage = shutil.disk_usage(self.paths.work_dir)
            free_gb = usage.free / 1024**3
        except OSError:
            return None
        if free_gb < required:
            drive = Path(self.paths.work_dir).anchor or str(self.paths.work_dir)
            return (
                f"磁盘空间不足：模型约 {size:g} GB，预计占用 {size * 1.05:.1f} GB（含余量共需 {required:g} GB），"
                f"当前可用 {free_gb:.1f} GB（{drive}）。请清理磁盘或更换存储位置后重试。"
            )
        return None

    def cancel(self, dep_id: str) -> dict[str, Any]:
        dep = self.get_deployment(dep_id)
        with self._lock:
            info = self._active.get(dep_id)
        if not info:
            raise DeployError("该部署已结束，无法取消")
        info["event"].set()
        self._append_log(dep_id, "收到取消请求，正在终止当前步骤…")
        return self.store.get_deployment(dep_id) or dep

    def pause(self, dep_id: str) -> dict[str, Any]:
        dep = self.get_deployment(dep_id)
        with self._lock:
            info = self._active.get(dep_id)
            if not info:
                raise DeployError("该部署已结束，无法暂停")
            info["paused"] = True
            info["event"].set()
        self._append_log(dep_id, "收到暂停请求，保留已下载断点，可稍后继续…")
        return self.store.get_deployment(dep_id) or dep

    def resume(self, dep_id: str) -> dict[str, Any]:
        """Continue a paused/cancelled/failed deployment with a fresh task."""

        dep = self.get_deployment(dep_id)
        status = str(dep.get("status") or "")
        if status in {"queued", "running"}:
            raise DeployError("该部署仍在进行中")
        options = dict(dep.get("options") or {})
        options["force"] = True
        options["resume"] = True
        options.pop("skip_disk_check", None)
        return self.submit(str(dep.get("model_id") or ""), runtime=dep.get("runtime"), options=options)

    def cleanup_partial(self, dep_id: str) -> dict[str, Any]:
        """Delete unfinished temp files belonging to a stopped deployment."""

        dep = self.get_deployment(dep_id)
        with self._lock:
            active = bool(self._active.get(dep_id))
            other_active = any(k != dep_id for k in self._active)
        if active:
            raise DeployError("部署仍在进行中，请先取消或暂停后再清理未完成文件")
        removed: list[str] = []
        targets: list[Path] = [self.paths.work_dir / dep_id]
        if not other_active:
            try:
                targets.extend(self.paths.work_dir.rglob("*.part"))
            except OSError:
                pass
        seen: set[str] = set()
        for target in targets:
            key = str(target)
            if key in seen or not target.exists():
                continue
            seen.add(key)
            try:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
                removed.append(key)
            except OSError:
                continue
        self._append_log(dep_id, f"已清理未完成文件 {len(removed)} 处")
        return {"deployment_id": dep_id, "removed": removed, "count": len(removed)}

    def get_logs(self, dep_id: str, tail: int = 200) -> dict[str, Any]:
        dep = self.get_deployment(dep_id)
        return {"deployment_id": dep_id, "log_path": dep.get("log_path"), "content": self._read_tail(dep.get("log_path"), tail)}

    @staticmethod
    def _read_tail(path: str | None, tail: int = 200) -> str:
        if not path:
            return ""
        file_path = Path(path)
        if not file_path.is_file():
            return ""
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-max(1, min(int(tail), 2000)):])
        except OSError:
            return ""

    # ---------------------------------------------------------- lifecycle
    def list_models(
        self,
        category: str | None = None,
        source: str | None = None,
        status: str | None = None,
        refresh: bool = False,
    ) -> list[dict[str, Any]]:
        models = self.store.list_models(category=category, source=source, status=status)
        if refresh:
            changed: list[dict[str, Any]] = []
            for record in models:
                if record.get("status") != "running":
                    continue
                adapter = self.adapters.get(record.get("runtime") or "")
                if adapter is None:
                    continue
                new_status = adapter.refresh_status(record)
                if new_status and new_status != record["status"]:
                    updated = self.store.update_model(record["uid"], status=new_status)
                    if updated:
                        changed.append(updated)
            if changed:
                models = self.store.list_models(category=category, source=source, status=status)
        return models

    def model_stats(self) -> dict[str, Any]:
        models = self.store.list_models()
        by_source: dict[str, int] = {}
        by_category: dict[str, int] = {}
        by_status: dict[str, int] = {}
        for m in models:
            by_source[m.get("source") or "?"] = by_source.get(m.get("source") or "?", 0) + 1
            by_category[m.get("category") or "?"] = by_category.get(m.get("category") or "?", 0) + 1
            by_status[m.get("status") or "?"] = by_status.get(m.get("status") or "?", 0) + 1
        return {"total": len(models), "by_source": by_source, "by_category": by_category, "by_status": by_status}

    def _require_model(self, uid: str) -> dict[str, Any]:
        record = self.store.get_model(uid)
        if not record:
            raise KeyError(f"模型不存在：{uid}")
        return record

    def _adapter(self, record: dict[str, Any]) -> RuntimeAdapter:
        adapter = self.adapters.get(record.get("runtime") or "")
        if adapter is None:
            raise DeployError(f"运行时 {record.get('runtime')} 没有可用适配器")
        return adapter

    def start_model(self, uid: str) -> dict[str, Any]:
        record = self._require_model(uid)
        if record.get("source") != "managed":
            endpoint = record.get("endpoint")
            if endpoint and http_ok(endpoint, timeout=2.0):
                return self.store.update_model(uid, status="running") or record
            raise DeployError("第三方模型由原工具管理，请在原工具中启动后重新扫描/接入")
        adapter = self._adapter(record)
        result = adapter.start_model(record, self.settings.get(), self.paths, self.pm) or {}
        meta = dict(record.get("metadata") or {})
        if result.get("owned_pid"):
            meta["owned_pid"] = result["owned_pid"]
        fields: dict[str, Any] = {"status": result.get("status") or "running", "metadata": meta}
        if result.get("endpoint"):
            fields["endpoint"] = result["endpoint"]
        if result.get("port"):
            fields["port"] = result["port"]
        if result.get("owned_pid"):
            fields["pid"] = result["owned_pid"]
        return self.store.update_model(uid, **fields) or record

    def stop_model(self, uid: str) -> dict[str, Any]:
        record = self._require_model(uid)
        if record.get("source") != "managed":
            return self.store.update_model(uid, status="stopped") or record
        adapter = self._adapter(record)
        detail = None
        if record.get("runtime") == "comfyui":
            shared = [
                m
                for m in self.store.list_models(status="running")
                if m["uid"] != uid and m.get("source") == "managed" and m.get("runtime") == "comfyui" and m.get("port") == record.get("port")
            ]
            if shared:
                detail = f"仍有 {len(shared)} 个其他 ComfyUI 模型共享该服务，仅停止当前模型入口"
                updated = self.store.update_model(uid, status="stopped")
                if updated:
                    updated["detail"] = detail
                return updated or record
        result = adapter.stop_model(record, self.settings.get(), self.paths, self.pm) or {}
        updated = self.store.update_model(uid, status=result.get("status") or "stopped") or record
        if result.get("detail"):
            updated["detail"] = result["detail"]
        return updated

    def restart_model(self, uid: str) -> dict[str, Any]:
        record = self._require_model(uid)
        if record.get("status") == "running":
            try:
                self.stop_model(uid)
            except DeployError:
                pass
        return self.start_model(uid)

    def uninstall_model(self, uid: str) -> dict[str, Any]:
        record = self._require_model(uid)
        if record.get("source") != "managed":
            self.store.delete_model(uid)
            return {"uid": uid, "detail": "已移除第三方模型接入记录（不会删除原工具中的文件）"}
        adapter = self._adapter(record)
        try:
            if record.get("status") == "running":
                self.stop_model(uid)
        except Exception:  # noqa: BLE001
            pass
        result = adapter.uninstall_model(record, self.settings.get(), self.paths, self.pm) or {}
        self.store.delete_model(uid)
        return {"uid": uid, "detail": result.get("detail") or "已卸载"}

    def model_logs(self, uid: str, tail: int = 200) -> dict[str, Any]:
        record = self._require_model(uid)
        meta = record.get("metadata") or {}
        dep_id = meta.get("deployment_id")
        if dep_id:
            dep = self.store.get_deployment(dep_id)
            if dep:
                return {"uid": uid, "deployment_id": dep_id, "content": self._read_tail(dep.get("log_path"), tail)}
        # Fall back to runtime log files for lifecycle logs.
        for candidate in ("ollama-serve.log", f"comfyui-{record.get('port') or 8188}.log"):
            path = self.paths.logs_dir / candidate
            if path.is_file():
                return {"uid": uid, "deployment_id": None, "content": self._read_tail(str(path), tail)}
        return {"uid": uid, "deployment_id": dep_id, "content": ""}

    def shutdown(self) -> None:
        with self._lock:
            for info in self._active.values():
                info["event"].set()
        self._pool.shutdown(wait=False, cancel_futures=True)