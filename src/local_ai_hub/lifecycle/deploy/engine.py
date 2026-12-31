"""Staged deployment pipeline and model lifecycle orchestration."""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import socket
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths
from local_ai_hub.lifecycle.core.catalog import ModelCatalog
from local_ai_hub.lifecycle.core.store import ModelStore
from local_ai_hub.lifecycle.deploy.adapters import RuntimeAdapter, default_adapters
from local_ai_hub.lifecycle.deploy.adapters.ollama import resolve_ollama_models_dir
from local_ai_hub.lifecycle.deploy.context import DeployCancelled, DeployContext, DeployError
from local_ai_hub.lifecycle.deploy.process_manager import ProcessManager
from local_ai_hub.lifecycle.deploy.runner import CommandRunner, http_ok
from local_ai_hub.lifecycle.deploy.task_ownership import OwnershipManager, TaskLock
from local_ai_hub.lifecycle.services.settings_service import SettingsService, resolve_comfyui_endpoint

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


class DeploymentStateError(DeployError):
    """Raised when a control action is invalid for the deployment's current status."""


# Statuses whose work dir / .part files may still be needed for a future resume.
_RETAINED_PARTIAL_STATUSES = ("queued", "running", "paused", "cancelled", "failed")
_RESUMABLE_STATUSES = {"paused", "cancelled", "failed"}
_CLEANUP_STATUSES = {"paused", "cancelled", "failed"}
#: 已落库终态、不再被调度的部署状态；内存 ``_active`` 条目尚未弹出时也以此为准。
_TERMINAL_STATUSES = {"succeeded", "partial", "failed", "cancelled"}
_ACTIVE_STATUSES = {"queued", "running"}
_INTERRUPTED_ERROR = (
    "上次运行中断：应用在部署完成前退出，任务已标记为失败；"
    "已保留断点文件，可点击「重试部署」继续或「清理未完成文件」。"
)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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
        self.ownership = OwnershipManager(self.paths.data_dir)
        self._owner_tag = self.ownership.owner_tag
        self._reconcile_interrupted_deployments()

    # ------------------------------------------------------- ownership helpers
    def _release_ownership(self, info: dict[str, Any]) -> None:
        """Release the model/task locks held by one active entry (idempotent)."""

        for key in ("model_lock", "task_lock"):
            lock = info.pop(key, None)
            if isinstance(lock, TaskLock):
                lock.release()

    def _reconcile_one(self, dep_id: str) -> bool:
        """Recover a single orphaned deployment after taking its task lock.

        Returns True when this engine marked the record failed; False when the
        lock was held by another live owner or the record is no longer active.
        """

        task_lock = self.ownership.acquire_deployment(dep_id, owner_tag=self._owner_tag)
        if task_lock is None:
            return False
        try:
            fresh = self.store.get_deployment(dep_id)
            if not fresh or fresh.get("status") not in {"queued", "running"}:
                return False
            previous_status = str(fresh.get("status") or "unknown")
            finished_at = _now()
            raw_stages = fresh.get("stages")
            stages = (
                [dict(stage) if isinstance(stage, dict) else stage for stage in raw_stages]
                if isinstance(raw_stages, list)
                else []
            )
            interrupted_stage: dict[str, Any] | None = None
            for stage in stages:
                if isinstance(stage, dict) and stage.get("status") == "running":
                    interrupted_stage = stage
                    break
            current_stage = fresh.get("current_stage")
            if interrupted_stage is None and current_stage:
                for stage in stages:
                    if (
                        isinstance(stage, dict)
                        and stage.get("id") == current_stage
                        and stage.get("status") == "pending"
                    ):
                        interrupted_stage = stage
                        break
            if interrupted_stage is not None:
                interrupted_stage["status"] = "failed"
                interrupted_stage["detail"] = "应用退出，阶段中断"
                interrupted_stage["finished_at"] = finished_at
            updated = self.store.cas_update_deployment(
                dep_id,
                ("queued", "running"),
                status="failed",
                stages=stages,
                error=_INTERRUPTED_ERROR,
                current_stage=None,
                finished_at=finished_at,
                owner_pid=None,
                owner_tag=None,
                owner_host=None,
                leased_at=None,
            )
            if updated is None:
                return False
            self._append_log(
                dep_id,
                f"启动对账：上次退出时任务仍处于 {previous_status}，已标记为失败；断点文件保留，可重试或清理未完成文件",
            )
            return True
        finally:
            task_lock.release()

    def _reconcile_interrupted_deployments(self) -> list[str]:
        """Reconcile records orphaned by a previous process without touching live ones.

        A persisted ``queued``/``running`` record is only treated as an orphan
        after this engine takes its per-deployment OS lock. If another live
        owner still holds the lock (second desktop, serve, MCP bridge, CLI), the
        record is left untouched: no failure write, no breakpoint deletion.
        Two processes starting the reconciliation at the same time cannot both
        recover the same task, because only one wins the lock.
        """

        reconciled: list[str] = []
        for dep in self.store.list_active_deployments():
            dep_id = str(dep.get("id") or "")
            if not dep_id or dep_id in self._active:
                continue
            if self._reconcile_one(dep_id):
                reconciled.append(dep_id)
            else:
                self._append_log(dep_id, "启动对账：任务由其他进程持有，保持原状态，未标记失败")
        return reconciled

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
        return self._enqueue(model, runtime, dict(options or {}))

    # --------------------------------------------------- existing GGUF托管
    def submit_existing_gguf(
        self,
        model_uid: str | None = None,
        model_path: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """显式把本机已有的 GGUF 交给受信 llama.cpp 托管（不下载、不复制原文件）。

        :param model_uid: 统一模型库中一条 ``source=discovered`` 的 GGUF 记录 uid。
        :param model_path: 本地既有 ``.gguf`` 文件绝对路径（与 ``model_uid`` 二选一）。
        :param options: 可含 ``port`` / ``alias`` / ``ctx_size`` / ``n_gpu_layers`` /
            ``force`` / ``llama_cpp_dir`` 等；磁盘空间预检对既有模型默认跳过。
        """

        options = dict(options or {})
        options.setdefault("skip_disk_check", True)
        model = self._resolve_existing_gguf(model_uid, model_path, options)
        options["existing_model_uid"] = model.get("existing_model_uid")
        return self._enqueue(model, "llamacpp", options)

    def _resolve_existing_gguf(
        self,
        model_uid: str | None,
        model_path: str | None,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        """Build a synthetic catalog-like model dict for an existing GGUF record/path."""

        if model_uid:
            record = self.store.get_model(str(model_uid))
            if not record:
                raise KeyError(f"模型不存在：{model_uid}")
            if record.get("source") != "discovered":
                raise DeployError("仅可托管扫描接入（discovered）的模型记录；已托管的模型请直接启动/重启")
            meta = record.get("metadata") or {}
            gguf_path = self._gguf_path_from_record(record)
            if gguf_path is None:
                raise DeployError("该接入记录未指向可用的 GGUF 文件，无法托管")
            if record.get("runtime") == "llamacpp" and record.get("endpoint"):
                raise DeployError("该记录已是外部 llama.cpp 服务在线模型，平台不会自动接管外部服务")
            size_gb = record.get("size_gb")
            if not size_gb:
                try:
                    size_gb = round(gguf_path.stat().st_size / 1e9, 2)
                except OSError:
                    size_gb = None
            alias = record.get("runtime_model") or gguf_path.stem
            model: dict[str, Any] = {
                "id": str(record["uid"]),
                "name": record.get("name") or gguf_path.stem,
                "category": record.get("category") or "text",
                "size_gb": size_gb,
                "runtime": "llamacpp",
                "runtime_model": alias,
                "gguf_path": str(gguf_path),
                "existing_model_uid": str(record["uid"]),
                "install_path": str(gguf_path),
                "deploy": {"llamacpp": {"model": alias}},
                "workbench": {"type": "chat"},
                "capabilities": ["chat"],
                "uncensored": bool(meta.get("uncensored")),
                "source_type": "official",
            }
            return model

        if model_path:
            raw = str(model_path).strip()
            if not raw:
                raise DeployError("请选择已发现的 GGUF 记录（model_uid）或本地 .gguf 文件路径（model_path）")
            gguf = Path(raw).expanduser()
            try:
                gguf = gguf.resolve()
            except OSError as exc:
                raise DeployError(f"GGUF 路径无法解析：{raw}（{exc}）") from exc
            if gguf.suffix.lower() != ".gguf":
                raise DeployError(f"指定文件不是 .gguf 格式：{gguf}")
            try:
                size_gb = round(gguf.stat().st_size / 1e9, 2)
            except OSError:
                size_gb = None
            digest = hashlib.sha1(str(gguf).lower().encode("utf-8", errors="replace")).hexdigest()[:10]
            model = {
                "id": f"gguf:{digest}",
                "name": gguf.stem,
                "category": "text",
                "size_gb": size_gb,
                "runtime": "llamacpp",
                "runtime_model": gguf.stem,
                "gguf_path": str(gguf),
                "existing_model_uid": None,
                "install_path": str(gguf),
                "deploy": {"llamacpp": {"model": gguf.stem}},
                "workbench": {"type": "chat"},
                "capabilities": ["chat"],
                "uncensored": False,
                "source_type": "official",
            }
            return model

        raise DeployError("请选择已发现的 GGUF 记录（model_uid）或本地 .gguf 文件路径（model_path）")

    @staticmethod
    def _gguf_path_from_record(record: dict[str, Any]) -> Path | None:
        """Resolve the GGUF file referenced by a discovered loose-GGUF record."""

        # Mirrors LlamaCppAdapter.resolve_gguf_path, kept here for engine-side checks.
        meta = record.get("metadata") or {}
        install_path = record.get("install_path") or meta.get("path")
        if isinstance(install_path, str) and install_path.strip():
            base = Path(install_path.strip()).expanduser()
            try:
                if base.is_file():
                    return base.resolve()
            except OSError:
                return None
            rel = record.get("runtime_model") or (meta.get("files") or [None])[0]
            if isinstance(rel, str) and rel.strip():
                return (base / rel.strip()).resolve()
        raw = meta.get("gguf_path")
        if isinstance(raw, str) and raw.strip():
            try:
                return Path(raw.strip()).expanduser().resolve()
            except OSError:
                return None
        return None

    def _enqueue(self, model: dict[str, Any], runtime: str, options: dict[str, Any]) -> dict[str, Any]:
        model_id = str(model["id"])
        if runtime not in self.adapters:
            raise DeployError(f"不支持的运行时：{runtime}")

        model_lock: TaskLock | None = None
        with self._lock:
            for dep_id, info in self._active.items():
                if info["model_id"] == model_id:
                    raise DeploymentConflict(f"模型 {model_id} 正在部署中（{dep_id}）")

            # Model-level cross-process mutex: one active deployment per model,
            # enforced by an OS file lock that other containers/processes must
            # also contend on.
            model_lock = self.ownership.acquire_model(model_id, owner_tag=self._owner_tag)
            if model_lock is None:
                raise DeploymentConflict(f"模型 {model_id} 正在其他进程部署中，请勿重复提交")

            try:
                active = self.store.get_active_deployment_for_model(model_id)
                if active and not options.get("force"):
                    raise DeploymentConflict(
                        f"模型 {model_id} 已有进行中的部署（状态：{active['status']}），请勿重复提交"
                    )
                uid = f"managed:{model_id}"
                existing = self.store.get_model(uid)
                if existing and not options.get("force"):
                    raise DeploymentConflict(
                        f"模型 {model_id} 已部署（状态：{existing['status']}），如需重新部署请传入 force=true"
                    )

                dep_id = f"dep-{uuid.uuid4().hex[:8]}"
                log_path = self.paths.logs_dir / f"deploy-{dep_id}.log"
                self.store.create_deployment(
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
                        "owner_pid": os.getpid(),
                        "owner_tag": self._owner_tag,
                        "owner_host": socket.gethostname() or "localhost",
                        "leased_at": _now(),
                    }
                )
                # Task lock is taken before the worker starts executing; a
                # concurrent reconciliation cannot mistake this fresh record for
                # an orphan.
                task_lock = self.ownership.acquire_deployment(dep_id, owner_tag=self._owner_tag)
                if task_lock is None:
                    self.store.cas_update_deployment(
                        dep_id,
                        ("queued", "running"),
                        status="failed",
                        error="启动竞态：任务被其他进程持有，请重试",
                        current_stage=None,
                        finished_at=_now(),
                    )
                    raise DeploymentConflict(f"模型 {model_id} 任务提交与其他进程冲突，请重试")
                cancel_event = threading.Event()
                self._active[dep_id] = {
                    "event": cancel_event,
                    "model_id": model_id,
                    "thread": None,
                    "started": time.time(),
                    "paused": False,
                    "task_lock": task_lock,
                    "model_lock": model_lock,
                }
                model_lock = None  # ownership handed to the active entry
            except BaseException:
                if model_lock is not None:
                    model_lock.release()
                raise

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
        return self.store.get_deployment(dep_id)

    def _update_progress(self, deployment_id: str, pct: int, message: str | None = None) -> None:
        pct = max(0, min(100, int(pct)))
        fields: dict[str, Any] = {"progress": pct}
        if message:
            # Mirror the progress message (size / percentage / live speed) onto
            # the running stage's detail so the desktop page and detail dialog
            # refresh it. Only touch a stage that is still ``running`` on an
            # active deployment: a terminal stage detail written by the stage
            # transition must not be clobbered by a late callback.
            dep = self.store.get_deployment(deployment_id)
            if dep and str(dep.get("status") or "") in {"queued", "running"}:
                current = dep.get("current_stage")
                stages = dep.get("stages") or []
                if current:
                    for stage in stages:
                        if (
                            isinstance(stage, dict)
                            and stage.get("id") == current
                            and stage.get("status") == "running"
                        ):
                            stage["detail"] = str(message)
                            fields["stages"] = stages
                            break
        self.store.update_deployment(deployment_id, **fields)
        if message:
            self._append_log(deployment_id, f"… {message}")

    # ------------------------------------------------------------ execute
    def _execute(self, dep_id: str, ctx: DeployContext, model: dict[str, Any], runtime: str) -> None:
        adapter = self.adapters[runtime]
        stages = _stage_templates()

        def persist(**fields: Any) -> None:
            self.store.update_deployment(dep_id, **fields)

        # The model/task locks are held until the terminal status has been
        # persisted. Releasing them earlier would let another process take the
        # lock and misjudge the still-running task (or resubmit the model)
        # before the final state is written. ``finally`` guarantees release on
        # every exit path, including unexpected exceptions.
        try:
            persist(status="running", started_at=None, current_stage=STAGE_DEFS[0][0])
            self._append_log(dep_id, f"开始部署：{model['name']}（{model['id']}）· 运行时 {adapter.label}")
            preflight_error = self._disk_preflight_error(
                model, ctx.options, runtime, note_sink=lambda msg: self._append_log(dep_id, msg)
            )
            if preflight_error:
                stages[0]["status"] = "failed"
                stages[0]["detail"] = preflight_error
                stages[0]["started_at"] = _now()
                stages[0]["finished_at"] = _now()
                self._append_log(dep_id, f"✗ {STAGE_DEFS[0][1]} 失败：{preflight_error}")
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
                info = self._active.get(dep_id)
            paused = bool(info and info.get("paused"))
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
        finally:
            # Release the ownership locks only after the terminal state has been
            # persisted. A missing active entry (e.g. already shut down) is a
            # no-op.
            with self._lock:
                final_info = self._active.pop(dep_id, None)
            if final_info is not None:
                self._release_ownership(final_info)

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
        gguf_parent = None
        if result.get("gguf_path"):
            with contextlib.suppress(OSError):
                gguf_parent = str(Path(result["gguf_path"]).resolve().parent)
        install_path = (
            result.get("comfyui_root")
            or (str(Path(result["model_dir"]).parent) if result.get("model_dir") else None)
            or gguf_parent
            or str(self.paths.work_dir / dep_id)
        )
        metadata: dict[str, Any] = {
            **prior_meta,
            "deployment_id": dep_id,
            "comfyui_root": result.get("comfyui_root"),
            "comfyui_python": result.get("comfyui_python"),
            "owned_pid": result.get("owned_pid") or prior_meta.get("owned_pid"),
            "installed_files": result.get("installed_files") or prior_meta.get("installed_files") or [],
            "workflow": result.get("workflow"),
            "needs_workflow_template": result.get("needs_workflow_template", False),
            "venv_dir": result.get("venv_dir"),
            "model_dir": result.get("model_dir"),
            "weights_dir": result.get("weights_dir"),
            "venv_py": result.get("venv_py"),
            "gguf_path": result.get("gguf_path") or prior_meta.get("gguf_path"),
            "existing_model_uid": result.get("existing_model_uid") or prior_meta.get("existing_model_uid"),
            "alias": result.get("runtime_model") or prior_meta.get("alias"),
            "llama_server": result.get("llama_server") or prior_meta.get("llama_server"),
            "llama_cpp_dir": result.get("llama_cpp_dir") or prior_meta.get("llama_cpp_dir"),
            "workbench_type": (model.get("workbench") or {}).get("type"),
            "capabilities": model.get("capabilities"),
            "source_type": self.catalog.model_source(model),
            "uncensored": bool(model.get("uncensored")),
        }
        # Preserve adapter-provided ownership identity fields. When the adapter
        # does not return a field this run, keep the prior value instead of
        # overwriting it with None.
        for field in ("owned_create_time", "owned_port", "owned_root", "owned_cmdline"):
            if result.get(field) is not None:
                metadata[field] = result[field]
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

    @staticmethod
    def _disk_usage_safe(path: Path) -> tuple[Any, str]:
        """Probe disk usage, walking up to an existing ancestor if needed.

        Returns ``(usage, note)``; ``usage`` is ``None`` when the volume cannot
        be read.
        """

        probe = path
        for _ in range(6):
            try:
                return shutil.disk_usage(probe), ""
            except OSError:
                if probe.parent == probe:
                    break
                probe = probe.parent
        return None, f"无法读取 {path}"

    @staticmethod
    def _emit_note(note_sink: Any, message: str) -> None:
        if callable(note_sink):
            note_sink(message)

    def _disk_preflight_error(
        self,
        model: dict[str, Any],
        options: dict[str, Any] | None,
        runtime: str | None = None,
        note_sink: Any = None,
    ) -> str | None:
        """Refuse to start a large download when the target disk is too full.

        Python / ComfyUI / other runtimes write under ``work_dir`` and are
        checked against its actual disk. Ollama models live in Ollama's own
        storage (resolved via :func:`resolve_ollama_models_dir`); when that
        location cannot be reliably determined the check is skipped and the
        basis / limitation is passed to ``note_sink`` instead of blocking.
        """

        if (options or {}).get("skip_disk_check"):
            return None
        size = float(model.get("size_gb") or 0.0)
        if size <= 0:
            return None
        required = round(size * 1.05 + 2.0, 2)

        targets: list[tuple[Path, str]] = [(Path(self.paths.work_dir), "应用工作目录")]
        if runtime == "ollama":
            ollama_dir, basis = resolve_ollama_models_dir()
            if ollama_dir is None:
                self._emit_note(note_sink, f"Ollama 模型存储位置无法可靠确定（{basis}），跳过该盘空间校验")
            else:
                targets.append((ollama_dir, f"Ollama 模型存储盘（{basis}）"))

        for target, label in targets:
            usage, note = self._disk_usage_safe(target)
            if usage is None:
                self._emit_note(note_sink, f"{label} 所在盘不可读取（{target}），跳过该盘空间校验：{note}")
                continue
            free_gb = usage.free / 1024**3
            if free_gb < required:
                drive = target.anchor or str(target)
                return (
                    f"磁盘空间不足：模型约 {size:g} GB，预计占用 {size * 1.05:.1f} GB（含余量共需 {required:g} GB），"
                    f"当前可用 {free_gb:.1f} GB（{drive}）。请清理磁盘或更换存储位置后重试。"
                )
        return None

    def _locate(self, dep_id: str) -> tuple[str, dict[str, Any] | None]:
        """Locate ownership of a record: local active, remote-held, terminal, or orphan.

        ``remote`` means a live owner in another process holds the task lock;
        ``orphan`` means the record looks active but no lock is held, i.e. the
        previous owner died and the record should be reconciled before acting.
        ``terminal`` means the terminal state has already been persisted but the
        in-memory ``_active`` entry has not been popped yet: the persisted
        state wins, so the record must not be treated as active.
        """

        dep = self.store.get_deployment(dep_id)
        with self._lock:
            info = self._active.get(dep_id)
        if info is not None:
            status = str((dep or {}).get("status") or "")
            if status in _ACTIVE_STATUSES:
                return "local", info
            return "terminal", None
        if self.ownership.is_deployment_held(dep_id):
            return "remote", None
        return "orphan", None

    def cancel(self, dep_id: str) -> dict[str, Any]:
        dep = self.get_deployment(dep_id)
        status = str(dep.get("status") or "")
        if status in _TERMINAL_STATUSES:
            raise DeploymentStateError(f"该部署已结束（当前状态：{status}），无法取消")
        location, info = self._locate(dep_id)
        if location == "remote":
            raise DeploymentStateError("该部署由其他进程持有执行中，当前实例无法取消")
        if info is None:
            # Stale active record from a dead owner: reconcile lazily so it is
            # not stuck running forever, then report the terminal state.
            if status in _ACTIVE_STATUSES:
                self._reconcile_one(dep_id)
                dep = self.store.get_deployment(dep_id) or dep
                status = str(dep.get("status") or "unknown")
            raise DeploymentStateError(f"该部署已结束（当前状态：{status}），无法取消")
        # A cancel request must override a pause that has not been observed yet.
        info["paused"] = False
        info["event"].set()
        self._append_log(dep_id, "收到取消请求，正在终止当前步骤…")
        return self.store.get_deployment(dep_id) or dep

    def pause(self, dep_id: str) -> dict[str, Any]:
        dep = self.get_deployment(dep_id)
        status = str(dep.get("status") or "")
        if status in _TERMINAL_STATUSES:
            raise DeploymentStateError(f"该部署已结束（当前状态：{status}），无法暂停")
        location, info = self._locate(dep_id)
        if location == "remote":
            raise DeploymentStateError("该部署由其他进程持有执行中，当前实例无法暂停")
        if info is None:
            if status in _ACTIVE_STATUSES:
                self._reconcile_one(dep_id)
                dep = self.store.get_deployment(dep_id) or dep
                status = str(dep.get("status") or "unknown")
            raise DeploymentStateError(f"该部署已结束（当前状态：{status}），无法暂停")
        already_paused = bool(info.get("paused"))
        info["paused"] = True
        info["event"].set()
        if not already_paused:
            self._append_log(dep_id, "收到暂停请求，保留已下载断点，可稍后继续…")
        return self.store.get_deployment(dep_id) or dep

    def resume(self, dep_id: str) -> dict[str, Any]:
        """Continue a paused/cancelled/failed deployment with a fresh task."""

        dep = self.get_deployment(dep_id)
        status = str(dep.get("status") or "")
        if status in {"queued", "running"}:
            location, _ = self._locate(dep_id)
            if location == "remote":
                raise DeploymentStateError("该部署由其他进程持有执行中，无法重复开始")
            # Orphan from a dead owner: recover it before validating resume state.
            self._reconcile_one(dep_id)
            dep = self.store.get_deployment(dep_id) or dep
            status = str(dep.get("status") or "")
        if status in {"queued", "running"}:
            raise DeploymentStateError(f"该部署仍在进行中（当前状态：{status}），无法重复开始")
        if status not in _RESUMABLE_STATUSES:
            raise DeploymentStateError(
                f"该部署当前状态为 {status or 'unknown'}，无法继续部署（仅 paused / cancelled / failed 可继续）"
            )
        options = dict(dep.get("options") or {})
        options["force"] = True
        options["resume"] = True
        options["resumed_from"] = dep_id
        options.pop("skip_disk_check", None)
        return self.submit(str(dep.get("model_id") or ""), runtime=dep.get("runtime"), options=options)

    def cleanup_partial(self, dep_id: str) -> dict[str, Any]:
        """Delete unfinished files belonging to one stopped deployment.

        Safety rules:
        * Only paused / cancelled / failed deployments may be cleaned; active
          and successfully installed deployments are refused. A task owned by
          another process is detected through its cross-process lock and
          refused with an explicit state error instead of being treated as
          finished.
        * Only this deployment's own ``work_dir/<dep_id>`` directory is removed.
          There is deliberately no ``*.part`` sweep: files in shared directories,
          other deployments' directories, or anything with an unknown owner are
          left untouched.
        * The resolved path must stay directly under ``paths.work_dir``; symlink
          escapes are rejected. Ownership lock files live outside ``work_dir``
          and are never touched here.
        """

        dep = self.get_deployment(dep_id)
        status = str(dep.get("status") or "")
        location, info = self._locate(dep_id)
        if info is not None or status in _ACTIVE_STATUSES:
            if location == "remote":
                raise DeploymentStateError("部署由其他进程持有执行中，当前实例无法清理未完成文件")
            if info is None:
                # Stale active record from a dead owner: reconcile, then re-check.
                self._reconcile_one(dep_id)
                dep = self.store.get_deployment(dep_id) or dep
                status = str(dep.get("status") or "")
            if status in _ACTIVE_STATUSES:
                raise DeploymentStateError("部署仍在进行中，请先取消或暂停后再清理未完成文件")
        if status not in _CLEANUP_STATUSES:
            raise DeploymentStateError(
                f"该部署当前状态为 {status or 'unknown'}，仅 paused / cancelled / failed 可清理未完成文件"
            )
        work_dir = Path(self.paths.work_dir).resolve()
        deployment_path = work_dir / dep_id
        if deployment_path.is_symlink() or deployment_path.resolve().parent != work_dir:
            raise DeploymentStateError(f"部署工作目录不合法，已拒绝清理：{deployment_path}")
        deployment_dir = deployment_path.resolve()
        removed: list[str] = []
        if deployment_dir.exists():
            try:
                if deployment_dir.is_dir():
                    shutil.rmtree(deployment_dir, ignore_errors=True)
                else:
                    deployment_dir.unlink(missing_ok=True)
                removed.append(str(deployment_dir))
            except OSError:
                pass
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
        # Carry ownership identity forward only when the adapter supplies it;
        # a missing field keeps the prior metadata instead of nulling it out.
        for field in ("owned_pid", "owned_create_time", "owned_port", "owned_root", "owned_cmdline"):
            if result.get(field) is not None:
                meta[field] = result[field]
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
        resolved_port, _endpoint = resolve_comfyui_endpoint(record, self.settings.get())
        candidates = ["ollama-serve.log"]
        for port in (resolved_port, record.get("port"), 8188):
            try:
                candidate = f"comfyui-{int(port)}.log"
            except (TypeError, ValueError):
                continue
            if candidate not in candidates:
                candidates.append(candidate)
        for candidate in candidates:
            path = self.paths.logs_dir / candidate
            if path.is_file():
                return {"uid": uid, "deployment_id": None, "content": self._read_tail(str(path), tail)}
        return {"uid": uid, "deployment_id": dep_id, "content": ""}

    def shutdown(self, timeout: float = 5.0) -> None:
        # Signal workers to stop, but do not release or clear their ownership
        # locks here: a worker may still be writing its terminal state. The
        # locks are released by the worker itself once the final status has
        # been persisted (see ``_execute`` finally). Cancelled futures rely on
        # the OS releasing the lock when the process/handle goes away.
        with self._lock:
            for info in self._active.values():
                info["event"].set()
        # 先取消排队中的任务，再短超时等待活跃 worker 落终态；超时后不再阻塞退出，
        # 残留线程由进程结束回收。
        self._pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + timeout
        threads = list(getattr(self._pool, "_threads", ()))
        while threads and time.monotonic() < deadline:
            if not any(t.is_alive() for t in threads):
                break
            time.sleep(0.05)
        # 回收本 ProcessManager 托管的后台子进程（只动 owned 进程，不误杀外部实例）。
        with contextlib.suppress(Exception):
            self.pm.stop_all(timeout=timeout)