"""存储占用统计与白名单安全清理服务。

* :meth:`usage` 只读统计各分类占用，带 30 秒缓存；
* :meth:`clean` 仅清理白名单内的安全项（临时文件 / 旧日志 / 更新残留），
  models / outputs / drama 正片一律拒绝删除。

遍历带深度与文件数上限保护，跳过符号链接；每项删除前校验路径归属。
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("local_ai_hub.storage")

_MAX_WALK_FILES = 20000
_MAX_WALK_DEPTH = 6
_CACHE_TTL_SECONDS = 30

#: 允许清理的分类白名单；其余分类只读展示。
_CLEANABLE_KEYS = {"logs", "updates", "temp"}

_TEMP_SUFFIXES = {".part", ".tmp", ".temp", ".download"}
_LOG_RETENTION_DAYS = 14


def _now() -> float:
    return time.time()


def _safe_root(path: Path) -> Path | None:
    try:
        resolved = path.resolve(strict=False)
        if not resolved.exists():
            return None
        return resolved
    except OSError:
        return None


def _walk(root: Path) -> tuple[int, int, list[Path]]:
    total_bytes = 0
    files: list[Path] = []

    def _scandir(directory: Path, depth: int) -> None:
        nonlocal total_bytes
        if depth > _MAX_WALK_DEPTH or len(files) >= _MAX_WALK_FILES:
            return
        try:
            entries = list(directory.iterdir())
        except OSError as exc:
            logger.debug("跳过目录 %s：%s", directory, exc)
            return
        for entry in entries:
            if len(files) >= _MAX_WALK_FILES:
                return
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    _scandir(entry, depth + 1)
                elif entry.is_file():
                    total_bytes += entry.stat().st_size
                    files.append(entry)
            except OSError as exc:
                logger.debug("跳过条目 %s：%s", entry, exc)

    _scandir(root, 0)
    return total_bytes, len(files), files


class StorageService:
    """统计磁盘占用，并对白名单内的残留 / 临时文件做安全清理。"""

    def __init__(self, paths: Any, container: Any) -> None:
        self.paths = paths
        self.c = container
        self._cache: dict[str, Any] = {}
        self._cache_at = 0.0

    # ------------------------------------------------------------- 分类
    def _category_roots(self) -> dict[str, tuple[Path | None, str, str]]:
        """返回 key -> (根目录, 标签, 说明)。"""

        drama_dir = self.paths.data_dir / "drama"
        updates_dir = self.paths.data_dir / "updates"
        return {
            "models": (
                self.paths.work_dir,
                "模型与部署运行时",
                "已部署模型、ComfyUI / Ollama 等运行时与环境",
            ),
            "outputs": (self.paths.outputs_dir, "生成产物", "工作台输出的图片与生成记录产物"),
            "drama": (drama_dir, "AI 漫剧项目", "漫剧角色、分集、镜头与成片"),
            "logs": (self.paths.logs_dir, "运行日志", "部署 / 推理 / 服务日志"),
            "updates": (updates_dir, "更新残留", "更新安装包与下载残留"),
            "temp": (self.paths.work_dir, "临时文件", "未完成下载、失败部署的临时残留"),
        }

    def usage(self, force: bool = False) -> dict[str, Any]:
        now = _now()
        if not force and self._cache and now - self._cache_at < _CACHE_TTL_SECONDS:
            return dict(self._cache)

        categories: list[dict[str, Any]] = []
        total_bytes = 0
        for key, (root, label, detail) in self._category_roots().items():
            safe = _safe_root(root) if root is not None else None
            if safe is None:
                categories.append(
                    {
                        "key": key,
                        "label": label,
                        "bytes": 0,
                        "path": str(root) if root else "",
                        "safe_to_clean": key in _CLEANABLE_KEYS,
                        "cleanable_bytes": 0,
                        "file_count": 0,
                        "detail": detail,
                    }
                )
                continue
            total, file_count, files = _walk(safe)
            cleanable_bytes = self._cleanable_bytes(key, safe, files)
            total_bytes += total
            categories.append(
                {
                    "key": key,
                    "label": label,
                    "bytes": total,
                    "path": str(safe),
                    "safe_to_clean": key in _CLEANABLE_KEYS,
                    "cleanable_bytes": cleanable_bytes,
                    "file_count": file_count,
                    "detail": detail,
                }
            )

        result = {"total_bytes": total_bytes, "categories": categories}
        self._cache = result
        self._cache_at = now
        return result

    @staticmethod
    def _is_temp_file(path: Path) -> bool:
        return path.suffix.lower() in _TEMP_SUFFIXES

    def _cleanable_bytes(self, key: str, root: Path, files: list[Path]) -> int:
        if key not in _CLEANABLE_KEYS:
            return 0
        cutoff = datetime.now(UTC).timestamp() - _LOG_RETENTION_DAYS * 86400
        total = 0
        for path in files:
            try:
                if key == "temp" and self._is_temp_file(path):
                    total += path.stat().st_size
                elif key == "logs":
                    if path.stat().st_mtime < cutoff:
                        total += path.stat().st_size
                elif key == "updates":
                    suffix = path.suffix.lower()
                    if suffix in {".zip", ".exe", ".part", ".tmp"}:
                        total += path.stat().st_size
            except OSError:
                continue
        return total

    # ------------------------------------------------------------- 清理
    def clean(self, keys: list[str], *, dry_run: bool = False) -> dict[str, Any]:
        """清理白名单分类内的安全项。

        ``dry_run=True`` 只返回预览（将释放的字节 / 文件数 / 明细），不删除。
        非白名单分类直接跳过并记入 ``skipped``。
        """

        roots = self._category_roots()
        items: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        freed_bytes = 0
        removed_files = 0

        for key in keys:
            key = str(key or "").strip()
            if key not in roots:
                skipped.append({"key": key, "reason": "未知分类"})
                continue
            if key not in _CLEANABLE_KEYS:
                skipped.append({"key": key, "reason": "该分类受保护，不允许清理"})
                continue
            root_label, detail = roots[key][1], roots[key][2]
            root = _safe_root(roots[key][0])
            if root is None:
                skipped.append({"key": key, "reason": "目录不存在"})
                continue
            _, _, files = _walk(root)
            target_files: list[Path] = []
            for path in files:
                if self._should_remove(key, path):
                    target_files.append(path)

            category_bytes = 0
            for path in target_files:
                try:
                    size = path.stat().st_size
                    if not dry_run:
                        path.unlink()
                    category_bytes += size
                except OSError as exc:
                    logger.debug("删除临时文件失败 %s：%s", path, exc)
                    continue
            freed_bytes += category_bytes
            removed_files += len(target_files)
            items.append(
                {
                    "key": key,
                    "label": root_label,
                    "detail": detail,
                    "files": [str(p) for p in target_files[:50]],
                    "file_count": len(target_files),
                    "freed_bytes": category_bytes,
                }
            )

        if not dry_run:
            self._cache_at = 0.0
        return {
            "dry_run": dry_run,
            "freed_bytes": freed_bytes,
            "removed_files": removed_files,
            "items": items,
            "skipped": skipped,
        }

    def _should_remove(self, key: str, path: Path) -> bool:
        if key == "temp":
            return self._is_temp_file(path)
        if key == "logs":
            cutoff = datetime.now(UTC).timestamp() - _LOG_RETENTION_DAYS * 86400
            try:
                return path.stat().st_mtime < cutoff
            except OSError:
                return False
        if key == "updates":
            return path.suffix.lower() in {".zip", ".exe", ".part", ".tmp"}
        return False
