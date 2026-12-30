"""End-to-end production pipeline for AI comic-drama projects.

Fixed stage order::

    script → assets → whitebox → keyframe → video → voice → upscale → compose

* ``script`` / ``assets`` / ``compose`` are project-level stages.
* ``whitebox`` / ``keyframe`` / ``video`` / ``voice`` / ``upscale`` run per shot.

Every stage first asks :class:`~local_ai_hub.drama.providers.ProviderRegistry`
for a real provider; when none is available it writes a placeholder preview
that is explicitly marked ``simulated: True`` (never a fake success).  Runs are
synchronous, resumable (done stages are skipped unless ``force=True``) and
idempotent (``idempotency_key``).
"""

from __future__ import annotations

import html
import json
import threading
from typing import Any

from . import h3_tela, models, prompts, routing
from .models import (
    CHARACTER_ROLE_LABELS,
    PROJECT_STAGES,
    RECONCILE_INTERRUPTED_MESSAGE,
    SHOT_STAGES,
    STAGE_LABELS,
    STAGES,
    TASK_TERMINAL_STATUSES,
    DramaStateError,
    DramaValidationError,
    find_shot,
    new_id,
    new_task,
    normalize_project,
    now_iso,
    project_progress,
    refresh_shot_status,
    task_brief,
    validate_stage_list,
)
from .providers import ProviderError
from .templates import TemplateLibrary

PLACEHOLDER_NOTE = "未配置真实服务，已生成占位预览（simulated=true），不代表真实生成结果。"
SKIPPED_STAGE_NOTE = "按当前流程设置省略"


# ------------------------------------------------------------------ SVG util
def _svg_document(title: str, subtitle: str, lines: list[str], footer: str, *, accent: str = "#b6f36a") -> str:
    esc = html.escape
    height = 300 + max(0, len(lines) - 1) * 30
    body = "".join(
        f'<text x="48" y="{182 + idx * 30}" font-size="19" fill="#e8edf5">{esc(line)}</text>'
        for idx, line in enumerate(lines)
    )
    h = max(540, height)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="{h}" viewBox="0 0 960 {h}">'
        f'<rect width="100%" height="100%" fill="#0d1117"/>'
        f'<rect x="24" y="24" width="912" height="{h - 48}" rx="18" fill="#111821" stroke="#263244" stroke-width="2"/>'
        f'<rect x="48" y="58" width="8" height="46" rx="4" fill="{accent}"/>'
        f'<text x="72" y="94" font-size="34" font-weight="700" fill="#ffffff">{esc(title)}</text>'
        f'<text x="72" y="132" font-size="20" fill="#9fb0c6">{esc(subtitle)}</text>'
        f"{body}"
        f'<text x="48" y="{h - 52}" font-size="17" fill="{accent}">{esc(footer)}</text>'
        "</svg>"
    )


def _char_name_map(project: dict[str, Any]) -> dict[str, str]:
    return {str(c.get("id")): str(c.get("name") or "") for c in project.get("characters") or []}


# ---------------------------------------------------------------- checklist
def build_checklist(project: dict[str, Any]) -> dict[str, Any]:
    """成片清单预览: per-episode / per-shot completion and artifact status."""

    progress = project_progress(project)
    episodes: list[dict[str, Any]] = []
    for episode in project.get("episodes") or []:
        ep_shots: list[dict[str, Any]] = []
        for scene in episode.get("scenes") or []:
            for shot in scene.get("shots") or []:
                stage_view: dict[str, Any] = {}
                missing: list[str] = []
                for stage in SHOT_STAGES:
                    state = (shot.get("stages") or {}).get(stage) or {}
                    status = str(state.get("status") or "pending")
                    artifact = state.get("artifact") if isinstance(state.get("artifact"), dict) else None
                    stage_view[stage] = {
                        "status": status,
                        "simulated": bool(state.get("simulated")),
                        "provider": str(state.get("provider") or ""),
                        "artifact": (artifact or {}).get("path") if artifact else None,
                    }
                    if not models.stage_done(status):
                        missing.append(stage)
                ep_shots.append(
                    {
                        "shot_id": shot.get("id"),
                        "index": shot.get("index"),
                        "scene": scene.get("title"),
                        "title": shot.get("title"),
                        "duration_sec": shot.get("duration_sec"),
                        "status": shot.get("status"),
                        "stages": stage_view,
                        "missing": missing,
                        "preview_only": any(v["simulated"] for v in stage_view.values()),
                        "dialogue_lines": len(shot.get("dialogue") or []),
                        "inner_monologue": bool(shot.get("inner_monologue")),
                    }
                )
        total = len(ep_shots)
        done = sum(1 for item in ep_shots if not item["missing"])
        episodes.append(
            {
                "episode_id": episode.get("id"),
                "index": episode.get("index"),
                "title": episode.get("title"),
                "shots_total": total,
                "shots_done": done,
                "shots_preview": sum(1 for item in ep_shots if item["preview_only"]),
                "duration_sec": round(sum(float(item.get("duration_sec") or 0) for item in ep_shots), 1),
                "shots": ep_shots,
            }
        )
    complete = (
        bool(progress.get("shots_total")) and progress.get("shots_failed", 0) == 0 and not progress.get("current_stage")
    )
    return {
        "project_id": project.get("id"),
        "title": project.get("title"),
        "generated_at": now_iso(),
        "shots_total": progress.get("shots_total", 0),
        "shots_done": progress.get("shots_done", 0),
        "shots_failed": progress.get("shots_failed", 0),
        "percent": progress.get("percent", 0),
        "complete": complete,
        "preview_only": bool(progress.get("preview_only")),
        "current_stage": progress.get("current_stage"),
        "stages": progress.get("stages", {}),
        "characters": [
            {"id": c.get("id"), "name": c.get("name"), "role": c.get("role"), "status": c.get("status")}
            for c in project.get("characters") or []
        ],
        "episodes": episodes,
    }


def build_srt(project: dict[str, Any], characters: list[dict[str, Any]] | None = None) -> str:
    """Subtitle file for all episodes (dialogue + inner monologue as 旁白)."""

    chars = characters if characters is not None else project.get("characters") or []

    def stamp(seconds: float) -> str:
        ms = int(round(seconds * 1000))
        return f"{ms // 3600000:02d}:{(ms // 60000) % 60:02d}:{(ms // 1000) % 60:02d},{ms % 1000:03d}"

    blocks: list[str] = []
    cursor = 0.0
    counter = 1
    for _episode, _scene, shot in models.iter_shots(project):
        shot_duration = float(shot.get("duration_sec") or 4.0)
        lines = prompts.compose_tts_lines(shot, characters=chars)
        total_line_time = sum(float(line.get("duration_sec") or 1.0) for line in lines)
        scale = shot_duration / total_line_time if total_line_time > shot_duration and total_line_time > 0 else 1.0
        t = cursor
        for line in lines:
            dur = max(0.6, float(line.get("duration_sec") or 1.0) * scale)
            text = line["text"]
            speaker = str(line.get("speaker") or "").strip()
            prefix = ""
            if line.get("kind") == "inner_monologue":
                prefix = "（心声）"
            elif speaker:
                prefix = f"{speaker}："
            blocks.append(f"{counter}\n{stamp(t)} --> {stamp(min(cursor + shot_duration, t + dur))}\n{prefix}{text}\n")
            counter += 1
            t += dur
        cursor += shot_duration
    return "\n".join(blocks)


# ------------------------------------------------------------------- runner
class DramaPipeline:
    """Executes task runs against the file-backed store."""

    def __init__(self, service: Any):
        self.service = service
        self._run_lock = threading.RLock()
        #: 本进程内正在执行的任务 → 取消事件；对账/孤儿任务不在此表内。
        self._cancel_events: dict[str, threading.Event] = {}
        #: 本进程正在持有的跨进程任务所有权锁（task_id -> TaskLock）。
        self._task_locks: dict[str, Any] = {}
        try:
            from local_ai_hub.lifecycle.deploy.task_ownership import OwnershipManager

            self._ownership: Any = OwnershipManager(self.service.store.data_dir)
        except Exception:  # noqa: BLE001 - ownership is best-effort in isolated callers
            self._ownership = None

    # ------------------------------------------------------------ lifecycle
    def reconcile_stale_tasks(self) -> list[dict[str, Any]]:
        """Startup sweep: orphaned queued/running tasks are marked failed.

        Tasks locked by a live process in this or another process are skipped.
        """

        return self.service.store.reconcile_stale_tasks(
            RECONCILE_INTERRUPTED_MESSAGE, ownership=self._ownership
        )

    # ----------------------------------------------------------- entrypoints
    def continue_project(
        self,
        project_id: str,
        *,
        stages: list[str] | None = None,
        skip_stages: list[str] | None = None,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self._run(
            "continue",
            project_id,
            stages=stages,
            skip_stages=skip_stages,
            force=force,
            idempotency_key=idempotency_key,
        )

    def run_shot(
        self,
        project_id: str,
        shot_id: str,
        *,
        stages: list[str] | None = None,
        force: bool = True,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self._run(
            "shot", project_id, stages=stages, force=force, shot_id=shot_id, idempotency_key=idempotency_key
        )

    def rerun_failed(
        self,
        project_id: str,
        *,
        stages: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return self._run("rerun_failed", project_id, stages=stages, force=True, idempotency_key=idempotency_key)

    # ------------------------------------------------------------------ core
    def _find_existing(self, project_id: str, idempotency_key: str | None) -> dict[str, Any] | None:
        if not idempotency_key:
            return None
        store = self.service.store
        for task in store.list_tasks(project_id=project_id, limit=200):
            if task.get("idempotency_key") != idempotency_key:
                continue
            status = str(task.get("status") or "")
            if status in TASK_TERMINAL_STATUSES:
                # 已完成的任务直接复用，避免重复生成。
                return task
            if status in {"queued", "running"} and task["id"] in self._cancel_events:
                # 仅复用本进程内确实在跑的任务；进程崩溃后遗留的孤儿任务
                # （不在事件表内）不允许复用，应重新创建。
                return task
        return None

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        """Cancel a queued/running task; idempotent for already-cancelled ones.

        * 记录不存在 → :class:`DramaNotFound`（API 404）。
        * 已到终态（succeeded/partial/failed）→ :class:`DramaStateError`（API 409）。
        * 已是 cancelled → 直接返回（幂等）。
        """

        store = self.service.store
        task = store.load_task(task_id)
        status = str(task.get("status") or "")
        if status == "cancelled":
            return task_brief(task)
        if status in TASK_TERMINAL_STATUSES:
            raise DramaStateError(f"任务已结束（当前状态：{status}），无法取消")
        with store.lock:
            task["status"] = "cancelled"
            task["finished_at"] = now_iso()
            task["error"] = "已取消"
            task["progress"].update({"percent": 100, "message": "已取消", "current_stage": None})
            store.save_task(task)
            store.append_log(
                str(task.get("project_id") or ""),
                {
                    "task_id": task_id,
                    "stage": None,
                    "level": "warning",
                    "message": "任务已被取消",
                },
            )
        event = self._cancel_events.get(task_id)
        if event is not None:
            event.set()
        return task_brief(task)

    def _run(
        self,
        kind: str,
        project_id: str,
        *,
        stages: list[str] | None = None,
        skip_stages: list[str] | None = None,
        force: bool = False,
        shot_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        store = self.service.store
        requested = validate_stage_list(stages)
        skipped = validate_stage_list(skip_stages)
        if kind == "shot" and not requested:
            requested = list(SHOT_STAGES)
        # 幂等复用：终态任务直接返回；本进程内正在跑的 queued/running 任务也复用。
        existing = self._find_existing(project_id, idempotency_key)
        if existing is not None:
            brief = task_brief(existing)
            brief["idempotent_replay"] = True
            return brief

        project = store.load_project(project_id)
        task = new_task(
            kind,
            project_id=project_id,
            shot_id=shot_id,
            stages=requested,
            force=force,
            idempotency_key=idempotency_key,
        )
        cancel_event = threading.Event()
        self._cancel_events[task["id"]] = cancel_event
        task_lock = None
        if self._ownership is not None:
            task_lock = self._ownership.acquire_deployment(f"drama-task-{task['id']}")
            if task_lock is None:
                self._cancel_events.pop(task["id"], None)
                raise DramaStateError("该任务正在另一个 Local AI Hub 进程中执行，请稍后再试")
            self._task_locks[task["id"]] = task_lock
        try:
            if kind == "shot":
                find_shot(project, str(shot_id or ""))
            if kind == "rerun_failed":
                failed_stages, failed_shot_ids = self._collect_failed(project)
                if requested:
                    failed_stages = [s for s in failed_stages if s in requested] or [
                        s for s in STAGES if s in requested and s in SHOT_STAGES
                    ]
                task["requested_stages"] = failed_stages
                requested = failed_stages
                task["result"] = {"failed_shot_ids": sorted(failed_shot_ids)}
                if not requested:
                    task["status"] = "succeeded"
                    task["started_at"] = task["finished_at"] = now_iso()
                    task["progress"].update(
                        {"percent": 100, "message": "没有失败的镜头需要重跑", "total": 0, "done": 0}
                    )
                    task["result"].update({"message": "没有失败的镜头需要重跑", "preview": 0, "failed": 0})
                    store.save_task(task)
                    store.append_log(
                        project_id,
                        {
                            "task_id": task["id"],
                            "stage": None,
                            "level": "info",
                            "message": "重跑失败镜头：当前没有失败镜头",
                        },
                    )
                    return task_brief(task)
            ordered = [s for s in STAGES if s in requested] if requested else list(STAGES)
            effective_skips = [s for s in skipped if s in ordered]
            task["skip_stages"] = effective_skips

            # 任务先以「排队中」落库，便于界面展示等待状态；串行锁保证同一时刻只有一个任务在跑。
            with store.lock:
                store.save_task(task)
                store.append_log(
                    project_id,
                    {
                        "task_id": task["id"],
                        "stage": None,
                        "level": "info",
                        "message": "任务已排队，等待上一个任务完成…",
                    },
                )

            with self._run_lock:
                # 等待期间被取消：保持 cancelled 终态，不再进入执行。
                if cancel_event.is_set():
                    return task_brief(task)
                with store.lock:
                    # 重新读取落库记录，避免覆盖期间被取消 / 对账改写。
                    task = store.load_task(task["id"])
                    if task.get("status") == "cancelled":
                        return task_brief(task)
                    task["status"] = "running"
                    task["started_at"] = now_iso()
                    if not isinstance(task.get("progress"), dict):
                        task["progress"] = {}
                    task["progress"]["total"] = self._work_total(project, ordered, kind, shot_id)
                    task["progress"]["message"] = "开始制作"
                    store.save_task(task)
                    store.append_log(
                        project_id,
                        {
                            "task_id": task["id"],
                            "stage": None,
                            "level": "info",
                            "message": f"任务开始：{kind}（阶段：{'、'.join(STAGE_LABELS[s] for s in ordered)}）",
                        },
                    )
                self._execute(project, task, ordered, force=force, kind=kind, shot_id=shot_id)
                project["updated_at"] = now_iso()
                project["revision"] = int(project.get("revision") or 1) + 1
                models.refresh_project(project)
                store.save_project(project)
                if task["status"] == "cancelled":
                    # 取消已在 cancel_task 落库；保持 cancelled 终态，不要被终态重算覆盖。
                    store.append_log(
                        project_id,
                        {"task_id": task["id"], "stage": None, "level": "warning", "message": "任务在执行中被取消"},
                    )
                else:
                    self._finalize(project, task)
                store.prune_tasks(models.MAX_TASKS_KEPT)
                return task_brief(task)
        finally:
            self._cancel_events.pop(task["id"], None)
            held = self._task_locks.pop(task["id"], None)
            if held is not None:
                held.release()

    def _collect_failed(self, project: dict[str, Any]) -> tuple[list[str], set[str]]:
        stage_names: list[str] = []
        shot_ids: set[str] = set()
        pipeline = project.get("pipeline") or {}
        for stage in PROJECT_STAGES:
            if (pipeline.get(stage) or {}).get("status") == "failed":
                stage_names.append(stage)
        for _episode, _scene, shot in models.iter_shots(project):
            shot_failed = False
            for stage in SHOT_STAGES:
                if ((shot.get("stages") or {}).get(stage) or {}).get("status") == "failed":
                    shot_failed = True
                    if stage not in stage_names:
                        stage_names.append(stage)
            if shot_failed or shot.get("status") == "failed":
                shot_ids.add(str(shot.get("id")))
        ordered = [s for s in STAGES if s in stage_names]
        return ordered, shot_ids

    def _work_total(self, project: dict[str, Any], ordered: list[str], kind: str, shot_id: str | None) -> int:
        shots = [s for _e, _sc, s in models.iter_shots(project)]
        if kind == "shot":
            shots = [s for s in shots if s.get("id") == shot_id]
        if kind == "rerun_failed":
            _stages, failed_ids = self._collect_failed(project)
            shots = [s for s in shots if s.get("id") in failed_ids]
        total = 0
        for stage in ordered:
            total += 1 if stage in PROJECT_STAGES else len(shots)
        return total

    # -------------------------------------------------------------- execution
    def _execute(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        ordered: list[str],
        *,
        force: bool,
        kind: str,
        shot_id: str | None,
    ) -> None:
        store = self.service.store
        shots = [s for _e, _sc, s in models.iter_shots(project)]
        if kind == "shot":
            shots = [s for s in shots if s.get("id") == shot_id]
        if kind == "rerun_failed":
            _stages, failed_ids = self._collect_failed(project)
            shots = [s for s in shots if s.get("id") in failed_ids]
        cancel_event = self._cancel_events.get(task["id"])
        skip_stages = set(str(s) for s in (task.get("skip_stages") or []))
        for stage in ordered:
            if cancel_event is not None and cancel_event.is_set():
                task["status"] = "cancelled"
                task["finished_at"] = now_iso()
                task["error"] = "已取消"
                task["progress"].update({"message": "已取消", "current_stage": None})
                store.save_task(task)
                break
            if not isinstance(task.get("progress"), dict):
                task["progress"] = {}
            task["progress"]["current_stage"] = stage
            if stage in skip_stages:
                task["progress"]["message"] = f"正在跳过：{STAGE_LABELS[stage]}"
                store.save_task(task)
                self._skip_stage(project, task, stage, shots, force=force)
            else:
                task["progress"]["message"] = f"正在执行：{STAGE_LABELS[stage]}"
                store.save_task(task)
                if stage in PROJECT_STAGES:
                    self._execute_project_stage(project, task, stage, force=force, kind=kind)
                else:
                    self._execute_shot_stage(project, task, stage, shots, force=force)
            store.save_project(project)
            store.save_task(task)
        task["progress"]["current_stage"] = None

    def _skip_stage(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        stage: str,
        shots: list[dict[str, Any]],
        *,
        force: bool,
    ) -> None:
        """Mark a stage as intentionally skipped without invoking its provider."""

        store = self.service.store
        if stage in PROJECT_STAGES:
            pipeline = project.setdefault("pipeline", {})
            current = pipeline.get(stage) or {}
            if not force and current.get("status") in models.DONE_STATUSES:
                self._bump(task, stage, "skipped")
                return
            pipeline[stage] = {
                "status": "skipped",
                "task_id": task["id"],
                "attempts": int(current.get("attempts") or 0) + 1,
                "simulated": False,
                "note": SKIPPED_STAGE_NOTE,
                "error": None,
                "updated_at": now_iso(),
            }
            self._bump(task, stage, "skipped")
            store.append_log(
                project["id"],
                {
                    "task_id": task["id"],
                    "stage": stage,
                    "level": "info",
                    "message": f"{STAGE_LABELS[stage]}：{SKIPPED_STAGE_NOTE}",
                },
            )
            return

        for shot in shots:
            state = (shot.get("stages") or {}).get(stage) or models.stage_state()
            if not force and state.get("status") in models.DONE_STATUSES:
                self._bump(task, stage, "skipped")
                continue
            stamp = now_iso()
            shot.setdefault("stages", {})[stage] = {
                "status": "skipped",
                "artifact": None,
                "attempts": int(state.get("attempts") or 0),
                "error": None,
                "simulated": False,
                "provider": "",
                "updated_at": stamp,
            }
            history = shot.setdefault("history", [])
            history.append({"ts": stamp, "stage": stage, "status": "skipped", "provider": "", "simulated": False})
            del history[:-20]
            refresh_shot_status(shot)
            shot["updated_at"] = stamp
            self._bump(task, stage, "skipped")
            store.append_log(
                project["id"],
                {
                    "task_id": task["id"],
                    "stage": stage,
                    "shot_id": shot.get("id"),
                    "level": "info",
                    "message": (
                        f"镜头 {shot.get('index')} {shot.get('title')} · {STAGE_LABELS[stage]}：{SKIPPED_STAGE_NOTE}"
                    ),
                },
            )

    def _bump(self, task: dict[str, Any], stage: str, key: str) -> None:
        results = task["stage_results"].setdefault(
            stage, {"done": 0, "preview": 0, "failed": 0, "skipped": 0, "status": "pending"}
        )
        results[key] = int(results.get(key, 0)) + 1
        if results.get("failed"):
            results["status"] = "partial" if (results.get("done") or results.get("preview")) else "failed"
        elif results.get("done"):
            results["status"] = "done"
        elif results.get("preview"):
            results["status"] = "preview"
        elif results.get("skipped"):
            results["status"] = "skipped"
        task["progress"]["done"] = int(task["progress"].get("done") or 0) + 1
        total = max(1, int(task["progress"].get("total") or 1))
        task["progress"]["percent"] = min(100, int(round(task["progress"]["done"] * 100 / total)))
        task["progress"]["message"] = f"{STAGE_LABELS.get(stage, stage)}：{task['progress']['done']}/{total}"
        task["progress"].update(models.task_progress_timings(task))

    def _execute_project_stage(
        self, project: dict[str, Any], task: dict[str, Any], stage: str, *, force: bool, kind: str
    ) -> None:
        store = self.service.store
        pipeline = project.setdefault("pipeline", {})
        current = pipeline.get(stage) or {}
        if not force and current.get("status") in models.DONE_STATUSES:
            self._bump(task, stage, "skipped")
            store.append_log(
                project["id"],
                {
                    "task_id": task["id"],
                    "stage": stage,
                    "level": "info",
                    "message": f"{STAGE_LABELS[stage]}：已完成，跳过",
                },
            )
            return
        if kind == "shot" and not task.get("requested_stages"):
            self._bump(task, stage, "skipped")
            return
        try:
            if stage == "script":
                status, simulated, note = self._stage_script(project, task, force=force)
            elif stage == "assets":
                status, simulated, note = self._stage_assets(project, task, force=force)
            else:
                status, simulated, note = self._stage_compose(project, task, force=force)
            pipeline = project.setdefault("pipeline", {})
            pipeline[stage] = {
                "status": status,
                "task_id": task["id"],
                "attempts": int(current.get("attempts") or 0) + 1,
                "simulated": simulated,
                "note": note,
                "error": None,
                "updated_at": now_iso(),
            }
            key = "preview" if status == "preview" else ("skipped" if status == "skipped" else "done")
            self._bump(task, stage, key)
            store.append_log(
                project["id"],
                {
                    "task_id": task["id"],
                    "stage": stage,
                    "level": "warn" if simulated else "info",
                    "message": f"{STAGE_LABELS[stage]}：{note}",
                },
            )
        except Exception as exc:  # noqa: BLE001 - a stage failure must not abort the whole run
            pipeline[stage] = {
                "status": "failed",
                "task_id": task["id"],
                "attempts": int(current.get("attempts") or 0) + 1,
                "simulated": False,
                "note": "",
                "error": str(exc),
                "error_friendly": models.friendly_error(exc),
                "updated_at": now_iso(),
            }
            self._bump(task, stage, "failed")
            store.append_log(
                project["id"],
                {
                    "task_id": task["id"],
                    "stage": stage,
                    "level": "error",
                    "message": f"{STAGE_LABELS[stage]}失败：{exc}",
                },
            )

    def _execute_shot_stage(
        self,
        project: dict[str, Any],
        task: dict[str, Any],
        stage: str,
        shots: list[dict[str, Any]],
        *,
        force: bool,
    ) -> None:
        store = self.service.store
        for shot in shots:
            state = (shot.get("stages") or {}).get(stage) or models.stage_state()
            if not force and state.get("status") in models.DONE_STATUSES:
                self._bump(task, stage, "skipped")
                continue
            previous_attempts = int(state.get("attempts") or 0)
            try:
                status, artifact, simulated, provider_name, note = self._run_shot_stage(project, shot, stage)
                state = {
                    "status": status,
                    "artifact": artifact,
                    "attempts": previous_attempts + 1,
                    "error": None,
                    "simulated": simulated,
                    "provider": provider_name,
                    "updated_at": now_iso(),
                }
                shot.setdefault("stages", {})[stage] = state
                history = shot.setdefault("history", [])
                history.append(
                    {
                        "ts": state["updated_at"],
                        "stage": stage,
                        "status": status,
                        "provider": provider_name,
                        "simulated": simulated,
                    }
                )
                del history[:-20]
                refresh_shot_status(shot)
                shot["updated_at"] = now_iso()
                key = "preview" if status == "preview" else ("skipped" if status == "skipped" else "done")
                self._bump(task, stage, key)
                stage_label = STAGE_LABELS[stage]
                sim_tag = "（占位预览）" if simulated else ""
                message = f"镜头 {shot.get('index')} {shot.get('title')} · {stage_label}：{status}{sim_tag}"
                if note:
                    message = f"{message} {note}"
                store.append_log(
                    project["id"],
                    {
                        "task_id": task["id"],
                        "stage": stage,
                        "shot_id": shot.get("id"),
                        "level": "warn" if simulated else "info",
                        "message": message,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                shot.setdefault("stages", {})[stage] = {
                    "status": "failed",
                    "artifact": None,
                    "attempts": previous_attempts + 1,
                    "error": str(exc),
                    "error_friendly": models.friendly_error(exc),
                    "simulated": False,
                    "provider": "",
                    "updated_at": now_iso(),
                }
                shot.setdefault("history", []).append(
                    {"ts": now_iso(), "stage": stage, "status": "failed", "error": str(exc)}
                )
                del shot["history"][:-20]
                refresh_shot_status(shot)
                shot["updated_at"] = now_iso()
                self._bump(task, stage, "failed")
                store.append_log(
                    project["id"],
                    {
                        "task_id": task["id"],
                        "stage": stage,
                        "shot_id": shot.get("id"),
                        "level": "error",
                        "message": f"镜头 {shot.get('index')} {shot.get('title')} · {STAGE_LABELS[stage]}失败：{exc}",
                    },
                )

    # ---------------------------------------------------------- stage: script
    def _workflow_pack_summaries(self) -> list[dict[str, Any]]:
        templates = getattr(self.service, "templates", None)
        if templates is None:
            return []
        try:
            summaries = []
            for pack in templates.list_kind("workflow_packs"):
                summaries.append(
                    {
                        "id": pack.get("id"),
                        "name": pack.get("name"),
                        "stage": pack.get("stage"),
                        "engine": pack.get("engine"),
                    }
                )
            return summaries
        except Exception:  # noqa: BLE001 - template listing must not break the pipeline
            return []

    def _stage_script(self, project: dict[str, Any], task: dict[str, Any], *, force: bool) -> tuple[str, bool, str]:
        templates: TemplateLibrary = self.service.templates
        has_shots = models.shot_total(project) > 0
        if has_shots and not force:
            prompts.apply_prompt_defaults(project)
            return "skipped", False, "已有分镜，跳过生成"
        provider = self.service.providers.resolve("llm", project, stage="script")
        cloud_script = routing.route_for(project, "script").get("mode") == "cloud"
        note = ""
        simulated = False
        degraded_reason = ""
        if provider is not None:
            request = {
                "task": "storyboard",
                "kind": "llm",
                "stage": "script",
                "project": project,
                "project_id": project["id"],
                "prompt": self._storyboard_prompt(project),
                "schema": "local-ai-hub.drama.storyboard",
                "provider_settings": (project.get("settings") or {}).get("providers") or {},
                "templates": {"workflow_packs": self._workflow_pack_summaries()},
            }
            try:
                result = provider.execute(request)
            except Exception as exc:  # noqa: BLE001 - local providers degrade to the built-in template
                if cloud_script:
                    # 显式云端路由失败必须让阶段失败，绝不静默回退本地模板。
                    raise ProviderError(f"云端剧本生成失败：{exc}") from exc
                degraded_reason = str(exc)
                self.service.store.append_log(
                    project["id"],
                    {"task_id": task["id"], "stage": "script", "level": "warn", "message": f"文本模型调用失败：{exc}"},
                )
                result = None
            storyboard = result.get("storyboard") if isinstance(result, dict) else None
            if isinstance(storyboard, dict) and storyboard.get("episodes"):
                merged = dict(project)
                merged["episodes"] = storyboard["episodes"]
                if storyboard.get("characters"):
                    merged["characters"] = storyboard["characters"]
                if storyboard.get("assets"):
                    merged["assets"] = storyboard["assets"]
                if storyboard.get("synopsis"):
                    merged["synopsis"] = storyboard["synopsis"]
                updated = normalize_project(merged, project_id=project["id"])
                pipeline = project.get("pipeline") or {}
                project.clear()
                project.update(updated)
                project["pipeline"] = pipeline
                prompts.apply_prompt_defaults(project)
                note = f"已调用文本模型生成分镜（{result.get('provider') or 'llm'}）"
                return "done", False, note
            note = "文本模型未返回可用分镜，已回退到题材模板。"
            simulated = True
        episodes = max(1, len(project.get("episodes") or []) or 1)
        storyboard = templates.build_storyboard(
            project.get("genre"),
            title=str(project.get("title") or ""),
            premise=str(project.get("logline") or project.get("synopsis") or ""),
            episodes=episodes,
            style_pack=str((project.get("style") or {}).get("style_pack") or ""),
        )
        if not project.get("characters"):
            project["characters"] = normalize_project({"characters": storyboard["characters"]})["characters"]
        if not project.get("assets"):
            project["assets"] = normalize_project({"assets": storyboard["assets"]})["assets"]
        merged = dict(project)
        merged["episodes"] = storyboard["episodes"]
        if not str(merged.get("genre") or "").strip():
            # 空白项目（先建后选，尚未选题材）直接继续制作时，沿用分镜实际采用的题材并写回。
            merged["genre"] = str(storyboard.get("genre") or "")
            if not str(merged.get("template_id") or "").strip() and merged["genre"]:
                merged["template_id"] = f"genre:{merged['genre']}"
        if not merged.get("logline"):
            merged["logline"] = storyboard["logline"]
        if not merged.get("synopsis"):
            merged["synopsis"] = storyboard["synopsis"]
        merged["pipeline"] = project.get("pipeline") or {}
        updated = normalize_project(merged, project_id=project["id"])
        project.clear()
        project.update(updated)
        prompts.apply_prompt_defaults(project)
        if degraded_reason:
            note = f"文本模型调用失败（{degraded_reason}），已回退到内置题材模板。"
        note = (note + " " if note else "") + "已按内置题材模板生成分镜骨架（未调用文本模型，可直接编辑后再进入下一步）"
        return ("preview" if simulated else "done"), simulated, note

    @staticmethod
    def _storyboard_prompt(project: dict[str, Any]) -> str:
        logline = project.get("logline") or project.get("synopsis")
        return (
            "请作为短剧分镜编剧，按以下设定输出一集漫剧分镜 JSON（episodes → scenes → shots 结构）。"
            "要求：节奏快、冲突前置；每个镜头写清 shot_size / camera_move / camera_angle / composition / lighting / "
            "action / dialogue（speaker,text,emotion）/ inner_monologue / sfx / bgm / "
            "whitebox（action_template,motion,frames）；"
            "多写克制的心理活动，台词自然不悬浮；血腥不猎奇、情感含蓄。\n"
            f"标题：{project.get('title')}\n题材：{project.get('genre')}\n梗概：{logline}\n"
        )

    @staticmethod
    def _character_sheet_prompt(character: dict[str, Any], appearance: str, fit: str) -> str:
        name = character.get("name")
        base = f"{name} 角色三视图设定稿：正面、侧面、背面全身站姿，{appearance}"
        if fit:
            return f"{base}；服装：{fit}；纯色背景，线条清晰，比例统一"
        return f"{base}；纯色背景，线条清晰，比例统一"

    # ---------------------------------------------------------- stage: assets
    def _stage_assets(self, project: dict[str, Any], task: dict[str, Any], *, force: bool) -> tuple[str, bool, str]:
        templates: TemplateLibrary = self.service.templates
        policy = (project.get("settings") or {}).get("approval_policy") or {}
        provider = self.service.providers.resolve("image", project, stage="assets")
        any_simulated = False
        for character in project.get("characters") or []:
            if not force and (character.get("three_view") or {}).get("image"):
                continue
            three_view = character.setdefault("three_view", {})
            appearance = str(character.get("appearance") or "").strip()
            fit = str(character.get("outfit") or "").strip()
            existing_prompt = str(three_view.get("prompt") or "").strip()
            prompt = existing_prompt or self._character_sheet_prompt(character, appearance, fit)
            three_view["prompt"] = prompt
            rel = f"assets/characters/{character['id']}.svg"
            role_label = CHARACTER_ROLE_LABELS.get(character.get("role"), "角色")
            placeholder_svg = _svg_document(
                f"{character.get('name')} · 角色三视图（占位）",
                f"{role_label} · 形象设定稿",
                [
                    "正面 / 侧面 / 背面 三视图占位卡",
                    f"外观：{appearance[:60]}",
                    f"服装：{fit[:60]}" if fit else "服装：见文字设定",
                    f"音色：{(character.get('voice') or {}).get('timbre') or '待定'}",
                ],
                PLACEHOLDER_NOTE,
            )
            artifact = self._asset_artifact(
                project,
                provider,
                kind="image",
                task="character_sheet",
                rel=rel,
                prompt=prompt,
                extra={"character": character},
                placeholder=placeholder_svg,
            )
            three_view["image"] = artifact
            if artifact.get("simulated"):
                any_simulated = True
            _apply_character_approval(character, policy)
            character["updated_at"] = now_iso()
        for asset in project.get("assets") or []:
            refs = asset.get("reference_images") if isinstance(asset.get("reference_images"), list) else []
            if not force and any(isinstance(r, dict) and r.get("path") for r in refs):
                continue
            desc = str(asset.get("description") or "").strip()
            name = str(asset.get("name") or "资产")
            kind_label = models.ASSET_KIND_LABELS.get(str(asset.get("kind")), "资产")
            prompt = (
                str(asset.get("prompt") or "").strip()
                or f"{name}（{kind_label}）概念设定图：{desc}；统一画风，干净背景"
            )
            asset["prompt"] = prompt
            rel = f"assets/library/{asset['id']}.svg"
            artifact = self._asset_artifact(
                project,
                provider,
                kind="image",
                task="asset_sheet",
                rel=rel,
                prompt=prompt,
                extra={"asset": asset},
                placeholder=lambda name=name, kind_label=kind_label, desc=desc: _svg_document(
                    f"{name} · {kind_label}（占位）",
                    "场景 / 道具资产参考图",
                    [desc[:64] or "暂无描述", "统一画风 · 作为镜头画面参考"],
                    PLACEHOLDER_NOTE,
                ),
            )
            asset["reference_images"] = [artifact]
            if artifact.get("simulated"):
                any_simulated = True
            if asset.get("status") in {"draft", "needs_approval"}:
                asset["status"] = "approved"
            asset["updated_at"] = now_iso()
        scripts = templates.style_of(str((project.get("style") or {}).get("style_pack") or ""))
        if scripts:
            project["style"].setdefault("positive", scripts.get("positive") or "")
        prompts.apply_prompt_defaults(project)
        pending = sum(1 for c in project.get("characters") or [] if c.get("status") == "needs_approval")
        chars_n = len(project.get("characters") or [])
        assets_n = len(project.get("assets") or [])
        note = f"角色 {chars_n} 个（待拍板 {pending} 个），资产 {assets_n} 个"
        if any_simulated:
            return "preview", True, note + "；" + PLACEHOLDER_NOTE
        return "done", False, note

    def _provider_extras(self, project: dict[str, Any]) -> dict[str, Any]:
        return {
            "provider_settings": (project.get("settings") or {}).get("providers") or {},
            "templates": {"workflow_packs": self._workflow_pack_summaries()},
        }

    def _asset_artifact(
        self,
        project: dict[str, Any],
        provider: Any,
        *,
        kind: str,
        task: str,
        rel: str,
        prompt: str,
        extra: dict[str, Any],
        placeholder: Any,
    ) -> dict[str, Any]:
        store = self.service.store
        if provider is not None:
            request = {
                "task": task,
                "kind": kind,
                "stage": "assets",
                "project": project,
                "project_id": project["id"],
                "prompt": prompt,
                "artifact_rel": rel,
                **extra,
                **self._provider_extras(project),
            }
            result = provider.execute(request)
            if isinstance(result, dict) and isinstance(result.get("artifact"), dict):
                return self._normalize_artifact(
                    project["id"],
                    result["artifact"],
                    provider=result.get("provider"),
                    simulated=bool(result.get("simulated")),
                )
        placeholder_body = placeholder if isinstance(placeholder, str) else placeholder()
        path = store.write_asset(project["id"], rel, placeholder_body)
        return {
            "kind": "svg",
            "path": path,
            "mime": "image/svg+xml",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }

    @staticmethod
    def _normalize_artifact(
        project_id: str, artifact: dict[str, Any], *, provider: Any = None, simulated: bool | None = None
    ) -> dict[str, Any]:
        out = dict(artifact)
        out.setdefault("kind", "image")
        out.setdefault("mime", "application/octet-stream")
        out.setdefault("provider", str(provider or out.get("provider") or ""))
        out["simulated"] = bool(out.get("simulated") if simulated is None else simulated)
        out.setdefault("created_at", now_iso())
        out["project_id"] = project_id
        return out

    # ------------------------------------------------------- per-shot stages
    def _run_shot_stage(
        self, project: dict[str, Any], shot: dict[str, Any], stage: str
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        kind = routing.STAGE_KINDS.get(stage, "image")
        provider = self.service.providers.resolve(kind, project, stage=stage)
        if stage == "whitebox":
            return self._shot_whitebox(project, shot, provider)
        if stage == "keyframe":
            return self._shot_keyframe(project, shot, provider)
        if stage == "video":
            return self._shot_video(project, shot, provider)
        if stage == "voice":
            return self._shot_voice(project, shot, provider)
        if stage == "upscale":
            return self._shot_upscale(project, shot, provider)
        raise DramaValidationError(f"未知镜头阶段：{stage}")

    def _try_provider(self, provider: Any, request: dict[str, Any]) -> dict[str, Any] | None:
        if provider is None:
            return None
        result = provider.execute(request)
        if not isinstance(result, dict):
            return None
        artifact = result.get("artifact")
        data_raw = result.get("data")
        data: dict[str, Any] = data_raw if isinstance(data_raw, dict) else {}
        if isinstance(artifact, dict):
            artifact = self._normalize_artifact(
                request["project_id"],
                artifact,
                provider=result.get("provider"),
                simulated=bool(result.get("simulated")),
            )
            meta = dict(artifact.get("meta") or {})
            meta.update(data.get("meta") or {})
            if data.get("files"):
                meta["files"] = data["files"]
            artifact["meta"] = meta
        status = str(result.get("status") or ("done" if artifact or data else "preview"))
        if status not in models.STAGE_STATUSES:
            status = "done" if artifact else "preview"
        return {
            "status": status,
            "artifact": artifact,
            "simulated": bool(result.get("simulated", status == "preview")),
            "provider": str(result.get("provider") or getattr(provider, "name", "provider")),
            "note": str(result.get("note") or ""),
            "data": data,
        }

    def _shot_whitebox(
        self, project: dict[str, Any], shot: dict[str, Any], provider: Any
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        templates: TemplateLibrary = self.service.templates
        whitebox_raw = shot.get("whitebox")
        whitebox: dict[str, Any] = whitebox_raw if isinstance(whitebox_raw, dict) else {}
        action_id = str(whitebox.get("action_template") or "")
        action_template = (
            templates.get("action_templates", action_id)
            if action_id and templates.has("action_templates", action_id)
            else None
        )
        if action_template is None:
            candidates = templates.list_kind("action_templates")
            action_template = candidates[len(str(shot.get("id") or "")) % len(candidates)] if candidates else {}
            whitebox["action_template"] = str(action_template.get("id") or "")
        descriptor = prompts.compose_whitebox_prompt(shot, action_template)
        whitebox.update(
            {
                k: descriptor[k]
                for k in ("action_template", "motion", "frames", "prompt")
                if descriptor.get(k) not in (None, "")
            }
        )
        shot["whitebox"] = whitebox
        rel = f"assets/shots/{shot['id']}/whitebox.svg"
        request = {
            "task": "whitebox",
            "kind": "whitebox",
            "stage": "whitebox",
            "project": project,
            "project_id": project["id"],
            "shot": shot,
            "prompt": descriptor["prompt"],
            "motion": descriptor["motion"],
            "frames": descriptor["frames"],
            "artifact_rel": rel,
            **self._provider_extras(project),
        }
        real = self._try_provider(provider, request)
        if real is not None:
            return real["status"], real["artifact"], real["simulated"], real["provider"], real["note"]
        chars = _char_name_map(project)
        cast = "、".join(chars.get(cid, cid) for cid in shot.get("characters") or []) or "无角色"
        camera = f"{shot.get('shot_size')} / {shot.get('camera_angle')} / 运镜：{shot.get('camera_move')}"
        duration = f"{shot.get('duration_sec')}s · {descriptor['frames']} 帧"
        svg = _svg_document(
            f"白模预演 · 镜头 {shot.get('index')} {shot.get('title')}",
            f"{camera} · {duration}",
            [
                f"角色：{cast}",
                f"走位动作：{descriptor['motion'][:56]}",
                f"构图：{str(shot.get('composition') or '按镜头设定')[:60]}",
                "■ 目标准星 →  ■ 运动轨迹 ───▶  □ 镜框推进",
            ],
            PLACEHOLDER_NOTE,
            accent="#7cc4ff",
        )
        path = self.service.store.write_asset(project["id"], rel, svg)
        artifact = {
            "kind": "svg",
            "path": path,
            "mime": "image/svg+xml",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }
        return (
            "preview",
            artifact,
            True,
            "placeholder",
            "白模占位分镜（动作模板：" + str(descriptor.get("action_template") or "默认") + "）",
        )

    def _shot_keyframe(
        self, project: dict[str, Any], shot: dict[str, Any], provider: Any
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        style = project.get("style") or {}
        prompt = str(shot.get("image_prompt") or "").strip() or prompts.compose_image_prompt(
            shot, characters=project.get("characters"), assets=project.get("assets"), style=style
        )
        if not shot.get("image_prompt"):
            shot["image_prompt"] = prompt
        if not shot.get("negative_prompt"):
            shot["negative_prompt"] = prompts.compose_negative_prompt(style)
        rel = f"assets/shots/{shot['id']}/keyframe.svg"
        resolution = style.get("resolution") or [960, 540]
        request = {
            "task": "keyframe",
            "kind": "image",
            "stage": "keyframe",
            "project": project,
            "project_id": project["id"],
            "shot": shot,
            "prompt": prompt,
            "negative_prompt": shot.get("negative_prompt") or "",
            "width": resolution[0],
            "height": resolution[1],
            "seed": abs(hash(str(shot.get("id")))) % 1000000,
            "artifact_rel": rel,
            **self._provider_extras(project),
        }
        real = self._try_provider(provider, request)
        if real is not None:
            return real["status"], real["artifact"], real["simulated"], real["provider"], real["note"]
        chars = _char_name_map(project)
        cast = "、".join(chars.get(cid, cid) for cid in shot.get("characters") or []) or "空镜"
        lines = [
            f"角色：{cast}",
            f"动作：{str(shot.get('action') or '—')[:60]}",
            f"提示词：{prompt[:64]}",
        ]
        if shot.get("inner_monologue"):
            lines.append(f"心理活动：{str(shot.get('inner_monologue'))[:54]}")
        svg = _svg_document(
            f"关键帧占位 · 镜头 {shot.get('index')} {shot.get('title')}",
            f"{shot.get('shot_size')} / {shot.get('camera_angle')} / 运镜：{shot.get('camera_move')}",
            lines,
            PLACEHOLDER_NOTE,
        )
        path = self.service.store.write_asset(project["id"], rel, svg)
        artifact = {
            "kind": "svg",
            "path": path,
            "mime": "image/svg+xml",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }
        return "preview", artifact, True, "placeholder", "关键帧占位图"

    def _shot_video(
        self, project: dict[str, Any], shot: dict[str, Any], provider: Any
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        style = project.get("style") or {}
        prompt = str(shot.get("video_prompt") or "").strip() or prompts.compose_video_prompt(
            shot, characters=project.get("characters"), assets=project.get("assets"), style=style
        )
        if not shot.get("video_prompt"):
            shot["video_prompt"] = prompt
        keyframe = ((shot.get("stages") or {}).get("keyframe") or {}).get("artifact") or {}
        rel = f"assets/shots/{shot['id']}/video_plan.json"
        # Pinned MiniMax H3 NVFP4 / tela 0.6.1 recipe (8GB+32GB verified).
        recipe = h3_tela.H3_RECIPE
        seed = abs(hash(str(shot.get("id")))) % 1000000 or 20261216
        request = {
            "task": "video",
            "kind": "video",
            "stage": "video",
            "project": project,
            "project_id": project["id"],
            "shot": shot,
            "prompt": prompt,
            "image": keyframe.get("path") if isinstance(keyframe, dict) else None,
            "duration_sec": shot.get("duration_sec"),
            "fps": recipe["fps"],
            "frames": recipe["frames"],
            "width": recipe["width"],
            "height": recipe["height"],
            "size": recipe["size"],
            "steps": recipe["steps"],
            "cfg": recipe["cfg"],
            "quant": recipe["quant"],
            "lora": recipe["lora"],
            "vram_budget": recipe["vram_budget"],
            "spark": recipe["spark"],
            "seed": seed,
            "artifact_rel": rel,
            **self._provider_extras(project),
        }
        has_real_keyframe = (
            isinstance(keyframe, dict)
            and not keyframe.get("simulated")
            and str(keyframe.get("kind") or "") != "svg"
            and bool(keyframe.get("path"))
            and str(keyframe.get("path") or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
        )
        if not has_real_keyframe:
            # Fail closed: H3 NVFP4 needs a real keyframe; never feed placeholder SVG
            # into tela or fake a video from a scaled PNG.
            provider = None
        real = self._try_provider(provider, request)
        if real is not None:
            return real["status"], real["artifact"], real["simulated"], real["provider"], real["note"]
        plan = {
            "shot_id": shot["id"],
            "duration_sec": shot.get("duration_sec"),
            "fps": recipe["fps"],
            "frames": recipe["frames"],
            "width": recipe["width"],
            "height": recipe["height"],
            "steps": recipe["steps"],
            "cfg": recipe["cfg"],
            "quant": recipe["quant"],
            "lora": recipe["lora"],
            "seed": seed,
            "prompt": prompt,
            "camera_move": shot.get("camera_move"),
            "source_keyframe": keyframe.get("path") if isinstance(keyframe, dict) else None,
            "tela_recipe": dict(recipe),
            "simulated": True,
            "note": PLACEHOLDER_NOTE + " 主线需要 tela 0.6.1 + MiniMax H3 NVFP4；不会用 Wan/LTX 或缩放 PNG 冒充视频。",
        }
        path = self.service.store.write_asset(project["id"], rel, json.dumps(plan, ensure_ascii=False, indent=2))
        artifact = {
            "kind": "json",
            "path": path,
            "mime": "application/json",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }
        return "preview", artifact, True, "placeholder", "视频生成计划（占位，非视频文件）"

    def _shot_voice(
        self, project: dict[str, Any], shot: dict[str, Any], provider: Any
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        lines = prompts.compose_tts_lines(shot, characters=project.get("characters"))
        if not lines:
            return "skipped", None, False, "", "本镜头无对白与心理活动"
        rel = f"assets/shots/{shot['id']}/voice_plan.json"
        request = {
            "task": "voice",
            "kind": "voice",
            "stage": "voice",
            "project": project,
            "project_id": project["id"],
            "shot": shot,
            "lines": lines,
            "artifact_rel": rel,
            **self._provider_extras(project),
        }
        real = self._try_provider(provider, request)
        if real is not None:
            return real["status"], real["artifact"], real["simulated"], real["provider"], real["note"]
        plan = {
            "shot_id": shot["id"],
            "lines": lines,
            "sfx": shot.get("sfx") or [],
            "bgm": shot.get("bgm") or "",
            "simulated": True,
            "note": PLACEHOLDER_NOTE,
        }
        path = self.service.store.write_asset(project["id"], rel, json.dumps(plan, ensure_ascii=False, indent=2))
        artifact = {
            "kind": "json",
            "path": path,
            "mime": "application/json",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }
        return "preview", artifact, True, "placeholder", f"配音清单占位（{len(lines)} 条语音）"

    def _shot_upscale(
        self, project: dict[str, Any], shot: dict[str, Any], provider: Any
    ) -> tuple[str, dict[str, Any] | None, bool, str, str]:
        project_up = (project.get("settings") or {}).get("upscale") or models.DEFAULT_UPSCALE
        cfg = models.normalize_upscale(shot.get("upscale"), base=project_up)
        if not cfg.get("enabled", True):
            return "skipped", None, False, "", "该镜头已关闭超分"
        video_state = (shot.get("stages") or {}).get("video") or {}
        video = video_state.get("artifact") or {}
        has_real_video = (
            isinstance(video, dict)
            and not video.get("simulated")
            and str(video.get("kind") or "") == "video"
            and bool(video.get("path"))
        )
        rel = f"assets/shots/{shot['id']}/upscale_plan.json"
        if not has_real_video:
            # Fail closed: never call upscale on a missing/placeholder video source.
            provider = None
        request = {
            "task": "upscale",
            "kind": "upscale",
            "stage": "upscale",
            "project": project,
            "project_id": project["id"],
            "shot": shot,
            "source": video.get("path") if isinstance(video, dict) else None,
            "from": cfg.get("from"),
            "to": cfg.get("to"),
            "model": cfg.get("model"),
            "engine": cfg.get("engine"),
            "artifact_rel": rel,
            **self._provider_extras(project),
        }
        real = self._try_provider(provider, request)
        if real is not None:
            return real["status"], real["artifact"], real["simulated"], real["provider"], real["note"]
        plan = {
            "shot_id": shot["id"],
            "model": cfg.get("model"),
            "engine": cfg.get("engine"),
            "from": cfg.get("from"),
            "to": cfg.get("to"),
            "scale": cfg.get("scale"),
            "source_video": video.get("path") if isinstance(video, dict) else None,
            "simulated": True,
            "note": PLACEHOLDER_NOTE,
        }
        path = self.service.store.write_asset(project["id"], rel, json.dumps(plan, ensure_ascii=False, indent=2))
        artifact = {
            "kind": "json",
            "path": path,
            "mime": "application/json",
            "simulated": True,
            "provider": "placeholder",
            "created_at": now_iso(),
        }
        return (
            "preview",
            artifact,
            True,
            "placeholder",
            f"超分计划：{cfg.get('model')} {cfg.get('from')} → {cfg.get('to')}",
        )

    # --------------------------------------------------------- stage: compose
    def _stage_compose(self, project: dict[str, Any], task: dict[str, Any], *, force: bool) -> tuple[str, bool, str]:
        store = self.service.store
        checklist = build_checklist(project)
        checklist_rel = store.write_asset(
            project["id"], "exports/checklist.json", json.dumps(checklist, ensure_ascii=False, indent=2)
        )
        subtitle_rels: list[str] = []
        for episode in checklist["episodes"]:
            ep_lines = [block for block in [self._episode_srt(project, str(episode.get("episode_id") or ""))] if block]
            if ep_lines:
                rel = store.write_asset(project["id"], f"exports/ep{episode.get('index')}-subtitles.srt", ep_lines[0])
                subtitle_rels.append(rel)
        any_simulated = bool(checklist.get("preview_only")) or not checklist.get("complete")
        exports_raw = project.get("exports")
        exports: list[dict[str, Any]] = list(exports_raw) if isinstance(exports_raw, list) else []
        checklist_entry = {
            "id": new_id("exp"),
            "kind": "checklist",
            "path": checklist_rel,
            "subtitle_paths": subtitle_rels,
            "created_at": now_iso(),
            "shots_total": checklist["shots_total"],
            "shots_done": checklist["shots_done"],
            "complete": bool(checklist.get("complete")),
            "simulated": any_simulated,
        }
        exports.append(checklist_entry)

        final_entry: dict[str, Any] | None = None
        compose_provider = self.service.providers.resolve("compose", project, stage="compose")
        if compose_provider is not None:
            try:
                result = compose_provider.execute(
                    {
                        "task": "compose",
                        "kind": "compose",
                        "stage": "compose",
                        "project": project,
                        "project_id": project["id"],
                        **self._provider_extras(project),
                    }
                )
            except ProviderError as exc:
                store.append_log(
                    project["id"],
                    {"task_id": task["id"], "stage": "compose", "level": "warn", "message": f"成片合成失败：{exc}"},
                )
                result = None
            if isinstance(result, dict) and isinstance(result.get("artifact"), dict) and not result.get("simulated"):
                artifact = self._normalize_artifact(
                    project["id"], result["artifact"], provider=result.get("provider"), simulated=False
                )
                final_entry = {
                    "id": new_id("exp"),
                    "kind": "final_video",
                    "path": artifact["path"],
                    "artifact": artifact,
                    "subtitle_paths": subtitle_rels,
                    "created_at": now_iso(),
                    "shots_total": checklist["shots_total"],
                    "shots_done": checklist["shots_done"],
                    "complete": True,
                    "simulated": False,
                }
                exports.append(final_entry)
        project["exports"] = exports[-30:]

        if final_entry is not None:
            note = f"已合成成片（{checklist['shots_done']}/{checklist['shots_total']} 镜头就绪）"
            return "done", False, note
        note = f"已生成成片清单预览（{checklist['shots_done']}/{checklist['shots_total']} 镜头就绪"
        if any_simulated:
            note += "；" + PLACEHOLDER_NOTE + "）"
            return "preview", True, note
        return "done", False, note + "）"

    @staticmethod
    def _episode_srt(project: dict[str, Any], episode_id: str) -> str:
        for episode in project.get("episodes") or []:
            if episode.get("id") != episode_id:
                continue
            sub_project = {**project, "episodes": [episode]}
            return build_srt(sub_project)
        return ""

    # -------------------------------------------------------------- finalize
    def _finalize(self, project: dict[str, Any], task: dict[str, Any]) -> None:
        store = self.service.store
        results = task.get("stage_results") or {}
        preview = sum(int(v.get("preview", 0)) for v in results.values())
        failed = sum(int(v.get("failed", 0)) for v in results.values())
        done = sum(int(v.get("done", 0)) for v in results.values())
        skipped = sum(int(v.get("skipped", 0)) for v in results.values())
        if failed and not (done or preview):
            status = "failed"
        elif failed:
            status = "partial"
        else:
            status = "succeeded"
        progress = project_progress(project)
        preview_note = f"（其中占位预览 {preview} 项）" if preview else ""
        message = {
            "succeeded": f"制作完成：执行 {done + preview} 项{preview_note}，跳过 {skipped} 项",
            "partial": f"部分完成：成功 {done + preview} 项（占位预览 {preview} 项），失败 {failed} 项，可重跑失败镜头",
            "failed": f"任务失败：{failed} 项失败，请查看日志",
        }[status]
        task["status"] = status
        task["finished_at"] = now_iso()
        task["progress"].update({"percent": 100, "message": message, "current_stage": None})
        task["progress"].update(models.task_progress_timings(task))
        if failed:
            task["error"] = f"{failed} 个项目失败，可执行「重跑失败镜头」"
            task["error_friendly"] = models.friendly_error("部分镜头或阶段失败")
        else:
            task["error"] = None
            task["error_friendly"] = None
        task["result"] = {
            **(task.get("result") or {}),
            "message": message,
            "preview": preview,
            "failed": failed,
            "done": done,
            "skipped": skipped,
            "simulated": preview > 0,
            "percent": progress["percent"],
            "next_stage": progress["current_stage"],
            "shots_total": progress["shots_total"],
            "shots_done": progress["shots_done"],
        }
        task["error"] = None if not failed else f"{failed} 个项目失败，可执行「重跑失败镜头」"
        store.save_task(task)
        store.append_log(
            project["id"],
            {
                "task_id": task["id"],
                "stage": None,
                "level": "error" if failed else "info",
                "message": f"任务结束：{message}",
            },
        )


# ---------------------------------------------------------------- approvals
def _apply_character_approval(character: dict[str, Any], policy: dict[str, Any]) -> None:
    """主角 / 有名字配角 / 状态变化需要人工拍板；一次性背景角色自动定稿。"""

    role = str(character.get("role") or "support")
    status = str(character.get("status") or "draft")
    if status == "approved":
        return
    needs = False
    if role in {"lead", "support"} and policy.get("leads_need_approval", True):
        needs = True
    if character.get("state_changes") and policy.get("state_changes_need_approval", True):
        needs = True
    if role == "extra" and policy.get("extras_auto_approve", True) and not character.get("state_changes"):
        character["status"] = "approved"
        character["needs_approval"] = False
        return
    if needs:
        character["status"] = "needs_approval"
        character["needs_approval"] = True


__all__ = ["DramaPipeline", "PLACEHOLDER_NOTE", "build_checklist", "build_srt"]
