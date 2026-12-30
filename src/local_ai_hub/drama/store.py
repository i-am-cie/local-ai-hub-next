"""Persistence layer for AI comic-drama projects.

Layout under ``<data_dir>/drama/``::

    projects/<project_id>/project.json   canonical project document (atomic write)
    projects/<project_id>/assets/...     generated artifacts (relative paths in project.json)
    projects/<project_id>/exports/...    成片清单 / 导出清单
    tasks/<task_id>.json                 task records (status, progress, stage results)
    logs/<project_id>.jsonl              append-only structured log (one JSON object per line)
    templates/                           user-imported style / workflow / genre template packs
    library.json                         installed user template packs (merged view stored separately)
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from .models import (
    MAX_TASKS_KEPT,
    DramaError,
    DramaNotFound,
    DramaValidationError,
    is_valid_id,
    now_iso,
)

_SAFE_REL = re.compile(r"^[A-Za-z0-9_\-./]+$")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


class DramaStore:
    """File-backed store; every mutation is guarded by a re-entrant lock."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "drama"
        self.projects_dir = self.root / "projects"
        self.tasks_dir = self.root / "tasks"
        self.logs_dir = self.root / "logs"
        self.templates_dir = self.root / "templates"
        self.lock = threading.RLock()
        self.ensure()

    def ensure(self) -> None:
        for directory in (self.root, self.projects_dir, self.tasks_dir, self.logs_dir, self.templates_dir):
            directory.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------- projects
    def _check_project_id(self, project_id: Any) -> str:
        if not is_valid_id(project_id) or not str(project_id).startswith("prj_"):
            raise DramaValidationError(f"非法的项目 id：{project_id}")
        return str(project_id)

    def project_dir(self, project_id: str) -> Path:
        return self.projects_dir / self._check_project_id(project_id)

    def project_file(self, project_id: str) -> Path:
        return self.project_dir(project_id) / "project.json"

    def project_ids(self) -> list[str]:
        if not self.projects_dir.is_dir():
            return []
        ids = []
        for entry in self.projects_dir.iterdir():
            if entry.is_dir() and (entry / "project.json").is_file() and is_valid_id(entry.name):
                ids.append(entry.name)
        return sorted(ids)

    def exists(self, project_id: str) -> bool:
        try:
            return self.project_file(project_id).is_file()
        except DramaError:
            return False

    def load_project(self, project_id: str) -> dict[str, Any]:
        path = self.project_file(project_id)
        if not path.is_file():
            raise DramaNotFound(f"项目不存在：{project_id}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DramaError(f"项目文件损坏：{project_id}（{exc}）") from exc
        if not isinstance(data, dict):
            raise DramaError(f"项目文件损坏：{project_id}")
        return data

    def save_project(self, project: dict[str, Any]) -> None:
        project_id = self._check_project_id(project.get("id"))
        with self.lock:
            self.project_dir(project_id).mkdir(parents=True, exist_ok=True)
            _atomic_write_text(self.project_file(project_id), _dump(project))

    def delete_project(self, project_id: str) -> bool:
        import shutil

        directory = self.project_dir(project_id)
        if not directory.is_dir():
            return False
        with self.lock:
            shutil.rmtree(directory, ignore_errors=False)
            self.delete_tasks_for_project(project_id)
            self.delete_log(project_id)
        return True

    def delete_tasks_for_project(self, project_id: str) -> int:
        """Remove task records belonging to a project; returns number deleted."""

        removed = 0
        with self.lock:
            for path in self.tasks_dir.glob("tsk_*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(data, dict) and data.get("project_id") == project_id:
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        continue
        return removed

    def delete_log(self, project_id: str) -> None:
        """Remove the project's append-only log file (kept for global/_global)."""

        if not is_valid_id(project_id):
            return
        path = self.logs_dir / f"{project_id}.jsonl"
        with self.lock:
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                return

    # --------------------------------------------------------------- assets
    def asset_dir(self, project_id: str, *parts: str) -> Path:
        directory = self.project_dir(project_id).joinpath("assets", *[p for p in parts if p])
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def reset_asset_subdir(self, project_id: str, sub: str) -> Path:
        import shutil

        directory = self.project_dir(project_id) / "assets" / sub
        if directory.is_dir():
            shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def write_asset(self, project_id: str, rel_path: str, data: bytes | str) -> str:
        """Write a file under the project dir and return the project-relative path."""

        rel = rel_path.replace("\\", "/").lstrip("/")
        if not rel or ".." in Path(rel).parts or not _SAFE_REL.match(rel):
            raise DramaValidationError(f"非法的资产路径：{rel_path}")
        target = self.project_dir(project_id) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            _atomic_write_text(target, data)
        else:
            tmp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return rel

    def resolve_asset(self, project_id: str, rel_path: str) -> Path:
        base = self.project_dir(project_id).resolve()
        rel = str(rel_path or "").replace("\\", "/").lstrip("/")
        target = (base / rel).resolve()
        if base != target and base not in target.parents:
            raise DramaValidationError(f"非法的资产路径：{rel_path}")
        return target

    def read_asset(self, project_id: str, rel_path: str) -> bytes:
        target = self.resolve_asset(project_id, rel_path)
        if not target.is_file():
            raise DramaNotFound(f"资产文件不存在：{rel_path}")
        return target.read_bytes()

    # ------------------------------------------------------------------ logs
    def _log_file(self, project_id: str) -> Path:
        if is_valid_id(project_id):
            return self.logs_dir / f"{project_id}.jsonl"
        return self.logs_dir / "_global.jsonl"

    def append_log(self, project_id: str, entry: dict[str, Any]) -> None:
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **entry}
        path = self._log_file(project_id)
        with self.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def read_logs(self, project_id: str, *, limit: int = 200, task_id: str | None = None) -> list[dict[str, Any]]:
        path = self._log_file(project_id)
        if not path.is_file():
            return []
        entries: list[dict[str, Any]] = []
        with self.lock:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        for line in lines[-max(1, min(limit * 4, 4000)) :]:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and (task_id is None or item.get("task_id") == task_id):
                entries.append(item)
        return entries[-limit:]

    # ----------------------------------------------------------------- tasks
    def _check_task_id(self, task_id: Any) -> str:
        if not is_valid_id(task_id) or not str(task_id).startswith("tsk_"):
            raise DramaValidationError(f"非法的任务 id：{task_id}")
        return str(task_id)

    def task_file(self, task_id: str) -> Path:
        return self.tasks_dir / f"{self._check_task_id(task_id)}.json"

    def save_task(self, task: dict[str, Any]) -> None:
        task_id = self._check_task_id(task.get("id"))
        with self.lock:
            _atomic_write_text(self.tasks_dir / f"{task_id}.json", _dump(task))

    def load_task(self, task_id: str) -> dict[str, Any]:
        path = self.task_file(task_id)
        if not path.is_file():
            raise DramaNotFound(f"任务不存在：{task_id}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DramaError(f"任务文件损坏：{task_id}（{exc}）") from exc
        return data if isinstance(data, dict) else {}

    def list_tasks(self, *, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if not self.tasks_dir.is_dir():
            return []
        tasks: list[dict[str, Any]] = []
        for path in self.tasks_dir.glob("tsk_*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            if project_id and data.get("project_id") != project_id:
                continue
            tasks.append(data)
        tasks.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")), reverse=True)
        return tasks[: max(1, limit)]

    @staticmethod
    def _safe_progress(task: dict[str, Any]) -> dict[str, Any]:
        """Return a dict progress payload even when a legacy record is corrupt."""

        progress = task.get("progress")
        if not isinstance(progress, dict):
            progress = {}
            task["progress"] = progress
        return progress

    def reconcile_stale_tasks(
        self, reason: str, *, ownership: Any = None
    ) -> list[dict[str, Any]]:
        """Mark orphaned queued/running tasks as failed.

        Cross-process ownership: a task still executing in another process
        holds an OS lock (``OwnershipManager.acquire_deployment("drama-task-…")``).
        Only records whose lock can be acquired are reconciled; tasks owned by a
        live process are skipped untouched. ``progress`` is validated first so
        corrupt legacy records can never crash startup reconciliation.
        """

        reconciled: list[dict[str, Any]] = []
        with self.lock:
            for task in self.list_tasks(limit=MAX_TASKS_KEPT):
                status = str(task.get("status") or "")
                if status not in {"queued", "running"}:
                    continue
                task_id = str(task.get("id") or "")
                task_lock = None
                if ownership is not None:
                    task_lock = ownership.acquire_deployment(f"drama-task-{task_id}")
                    if task_lock is None:
                        # Another live process still owns this task: never kill it.
                        continue
                try:
                    finished_at = now_iso()
                    task["status"] = "failed"
                    task["finished_at"] = finished_at
                    task["error"] = reason
                    self._safe_progress(task).update(
                        {"percent": 100, "message": reason, "current_stage": None}
                    )
                    self.save_task(task)
                    self.append_log(
                        str(task.get("project_id") or ""),
                        {
                            "task_id": task_id,
                            "stage": None,
                            "level": "warning",
                            "message": f"启动对账：上次进程退出时任务仍处于 {status}，已标记为失败（{reason}）",
                        },
                    )
                    reconciled.append(task)
                finally:
                    if task_lock is not None:
                        task_lock.release()
        return reconciled

    def prune_tasks(self, keep: int = 200) -> int:
        """Delete oldest task files beyond ``keep``; returns number removed."""

        paths = sorted(self.tasks_dir.glob("tsk_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        removed = 0
        for path in paths[max(1, keep) :]:
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        return removed
