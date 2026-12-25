"""统一「我的作品」聚合与安全删除服务。

作品分三类：工作台生成图片、聊天会话、AI 漫剧项目。服务层负责：

* 统一聚合为相同结构的条目（id / kind / title / 时间 / 大小 / 文件清单…）；
* 删除时按类型清理对应记录与产物文件，并做路径归属校验，防止越界删除；
* 为将来云同步保留可序列化的索引（:meth:`export_index`）。

所有路径都从 ``container.paths`` / 现有服务取得，不硬编码绝对路径。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import shutil
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("local_ai_hub.works")

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
# 遍历产物目录时的保护上限，避免异常目录结构拖垮后台任务。
_MAX_WALK_FILES = 20000
_MAX_WALK_DEPTH = 6


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _content_sha12(path: Path) -> str:
    """Return the first 12 hex chars of a file's content SHA-256 (stable across machines)."""

    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()[:12]
    except OSError:
        return hashlib.sha256(path.name.encode("utf-8")).hexdigest()[:12]


def _as_iso(value: Any) -> str:
    """把已有时间戳尽量规整为 ISO-8601 UTC 字符串；无法解析时原样返回。"""

    if not value:
        return _now_iso()
    text = str(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, TypeError):
        return text


def _safe_child(base: Path, name: str) -> Path | None:
    """返回 ``base/name`` 解析后的绝对路径；逃逸或越界时返回 ``None``。"""

    if not name or name in {".", ".."}:
        return None
    candidate = (base / name).resolve(strict=False)
    try:
        candidate.relative_to(base.resolve(strict=False))
    except ValueError:
        return None
    return candidate


def _walk_stats(root: Path) -> tuple[int, int, list[Path]]:
    """统计目录字节数 / 文件数 / 文件清单；跳过符号链接并带上限保护。"""

    total_bytes = 0
    file_count = 0
    files: list[Path] = []
    if not root.is_dir():
        return 0, 0, files

    base = root.resolve(strict=False)

    def _scandir(directory: Path, depth: int) -> None:
        nonlocal total_bytes, file_count
        if depth > _MAX_WALK_DEPTH or file_count >= _MAX_WALK_FILES:
            return
        try:
            entries = list(directory.iterdir())
        except OSError as exc:
            logger.debug("跳过目录 %s：%s", directory, exc)
            return
        for entry in entries:
            if file_count >= _MAX_WALK_FILES:
                return
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    _scandir(entry, depth + 1)
                elif entry.is_file():
                    size = entry.stat().st_size
                    total_bytes += size
                    file_count += 1
                    files.append(entry)
            except OSError as exc:
                logger.debug("跳过条目 %s：%s", entry, exc)

    _scandir(base, 0)
    return total_bytes, file_count, files


class WorksDeleteError(ValueError):
    """删除被拒绝（缺少/过期确认令牌，或包含未确认的定稿资产）。"""

    status_code = 400


class WorksApprovedDeleteBlocked(WorksDeleteError):
    """删除包含定稿角色/资产，必须先在预览中明确确认。"""

    status_code = 409


class WorksService:
    """聚合图片 / 对话 / 漫剧三类作品，并提供二次确认后的安全删除。"""

    _CONFIRM_TTL_SECONDS = 600.0

    def __init__(self, container: Any) -> None:
        self.c = container
        self.paths = container.paths
        self._confirm_tokens: dict[str, dict[str, Any]] = {}
        self._confirm_lock = threading.Lock()

    # ------------------------------------------------------------- 聚合
    def list_works(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "images": self._list_images(),
            "chats": self._list_chats(),
            "drama": self._list_drama(),
        }

    def _workbench_dir(self) -> Path:
        directory = self.paths.outputs_dir / "workbench"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    @staticmethod
    def _images_from_output(output: Any) -> list[dict[str, Any]]:
        if not isinstance(output, dict):
            return []
        images = output.get("images") or []
        if not isinstance(images, list):
            return []
        result: list[dict[str, Any]] = []
        for image in images:
            if isinstance(image, dict) and image.get("filename"):
                result.append(image)
        return result

    def _list_images(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        referenced: set[str] = set()
        gen_list = getattr(self.c.store, "list_generations", None)
        if callable(gen_list):
            try:
                generations = gen_list(limit=500)
            except Exception as exc:  # noqa: BLE001 - 后台聚合不崩
                logger.warning("读取生成历史失败：%s", exc)
                generations = []
        else:
            generations = []

        out_dir = self._workbench_dir()
        for gen in generations:
            kind = str(gen.get("kind") or "")
            if kind not in {"image", "comfyui"}:
                continue
            images = self._images_from_output(gen.get("output"))
            if not images:
                continue
            files: list[str] = []
            preview: str | None = None
            for image in images:
                filename = str(image["filename"])
                path = _safe_child(out_dir, filename)
                if path is not None and path.is_file():
                    files.append(str(path))
                    referenced.add(filename)
                    if preview is None:
                        preview = str(path)
            prompt = str(gen.get("prompt") or "").strip()
            title = (prompt[:24] + "…") if len(prompt) > 24 else (prompt or filename)
            params = gen.get("params") or {}
            size_bytes = 0
            for path_text in files:
                with _suppress_oserror():
                    size_bytes += Path(path_text).stat().st_size
            detail = "、".join(
                part for part in (str(gen.get("model_uid") or ""), str(params.get("size") or "")) if part
            )
            records.append(
                {
                    "id": f"image:{gen.get('id')}",
                    "kind": "image",
                    "title": title,
                    "created_at": _as_iso(gen.get("created_at")),
                    "updated_at": _as_iso(gen.get("created_at")),
                    "size_bytes": size_bytes,
                    "file_count": len(files),
                    "detail": detail or "工作台生成",
                    "preview": preview,
                    "files": files,
                    "meta": {"generation_id": gen.get("id"), "prompt": prompt},
                }
            )

        # 输出目录里没有历史记录可对应的孤儿图片，尽量纳入并允许清理。
        for path in sorted(out_dir.iterdir()):
            if path.is_symlink() or not path.is_file():
                continue
            if path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            if path.name in referenced:
                continue
            digest = _content_sha12(path)
            try:
                size_bytes = path.stat().st_size
            except OSError:
                size_bytes = 0
            records.append(
                {
                    "id": f"file:{digest}",
                    "kind": "image",
                    "title": path.name,
                    "created_at": _as_iso(datetime.fromtimestamp(path.stat().st_mtime, UTC)),
                    "updated_at": _as_iso(datetime.fromtimestamp(path.stat().st_mtime, UTC)),
                    "size_bytes": size_bytes,
                    "file_count": 1,
                    "detail": "孤儿图片（无生成记录）",
                    "preview": str(path),
                    "files": [str(path)],
                    "meta": {"orphan": True},
                }
            )
        return records

    def _list_chats(self) -> list[dict[str, Any]]:
        list_sessions = getattr(self.c.store, "list_chat_sessions", None)
        if not callable(list_sessions):
            return []
        try:
            sessions = list_sessions()
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取聊天会话失败：%s", exc)
            return []
        items: list[dict[str, Any]] = []
        for session in sessions:
            sid = str(session.get("id") or "")
            if not sid:
                continue
            message_count = int(session.get("message_count") or 0)
            preview = str(session.get("preview") or "").strip()
            title = str(session.get("title") or "新对话")
            model = str(session.get("model_id") or session.get("model_uid") or "")
            items.append(
                {
                    "id": f"chat:{sid}",
                    "kind": "chat",
                    "title": title,
                    "created_at": _as_iso(session.get("created_at")),
                    "updated_at": _as_iso(session.get("updated_at")),
                    "size_bytes": 0,
                    "file_count": message_count,
                    "detail": model or "本地对话",
                    "preview": None,
                    "files": [],
                    "meta": {"preview": preview, "message_count": message_count},
                }
            )
        return items

    def _drama_service(self) -> Any:
        return getattr(self.c, "drama", None)

    def _list_drama(self) -> list[dict[str, Any]]:
        drama = self._drama_service()
        if drama is None:
            return []
        list_projects = getattr(drama, "list_projects", None)
        if not callable(list_projects):
            return []
        try:
            projects = list_projects()
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取漫剧项目失败：%s", exc)
            return []
        if isinstance(projects, dict):
            projects = projects.get("projects") or projects.get("items") or []
        items: list[dict[str, Any]] = []
        store = getattr(drama, "store", None)
        for project in projects:
            if not isinstance(project, dict):
                continue
            pid = str(project.get("id") or "")
            if not pid:
                continue
            summary = project.get("summary") or project
            project_dir = None
            if store is not None:
                project_dir = getattr(store, "project_dir", None)
                if callable(project_dir):
                    project_dir = project_dir(pid)
            size_bytes = 0
            file_count = 0
            files: list[str] = []
            if project_dir is not None:
                size_bytes, file_count, files = _walk_stats(Path(project_dir))
            episodes = int(summary.get("episodes") or 0)
            shots = int(summary.get("shots") or summary.get("shots_total") or 0)
            characters = int(summary.get("characters") or 0)
            has_approved = False
            chars_approved = 0
            preview_fn = getattr(drama, "project_delete_preview", None)
            if callable(preview_fn):
                try:
                    dp = preview_fn(pid)
                    chars_approved = int(dp.get("characters_approved") or 0)
                    has_approved = bool(dp.get("has_approved"))
                except Exception:  # noqa: BLE001 - listing must not fail because one project is unreadable
                    pass
            detail = f"{episodes} 集 · {shots} 镜头 · {characters} 角色"
            items.append(
                {
                    "id": f"drama:{pid}",
                    "kind": "drama",
                    "title": str(project.get("title") or summary.get("title") or "未命名漫剧"),
                    "created_at": _as_iso(project.get("created_at") or summary.get("created_at")),
                    "updated_at": _as_iso(project.get("updated_at") or summary.get("updated_at")),
                    "size_bytes": size_bytes,
                    "file_count": file_count,
                    "detail": detail,
                    "preview": None,
                    "files": [str(Path(f)) for f in files[:200]],
                    "meta": {
                        "project_id": pid,
                        "episodes": episodes,
                        "shots": shots,
                        "characters": characters,
                        "characters_approved": chars_approved,
                        "has_approved": has_approved,
                        "percent": summary.get("percent"),
                        "file_count_total": file_count,
                    },
                }
            )
        return items

    # ------------------------------------------------------------- 删除确认令牌
    @staticmethod
    def _normalize_ids(ids: list[str]) -> list[str]:
        return [str(i or "").strip() for i in ids if str(i or "").strip()]

    def _prune_confirm_tokens(self, now: float) -> None:
        for token in [k for k, v in self._confirm_tokens.items() if float(v.get("expires_at") or 0) <= now]:
            self._confirm_tokens.pop(token, None)

    def _issue_confirm_token(self, ids: list[str], *, force_approved: bool = False) -> str:
        normalized = sorted(set(self._normalize_ids(ids)))
        token = secrets.token_urlsafe(24)
        now = time.time()
        with self._confirm_lock:
            self._prune_confirm_tokens(now)
            self._confirm_tokens[token] = {
                "ids": frozenset(normalized),
                "force_approved": bool(force_approved),
                "expires_at": now + self._CONFIRM_TTL_SECONDS,
            }
        return token

    def issue_confirm_token(self, ids: list[str], *, force_approved: bool = False) -> str:
        """为指定作品 ID 集合签发一次性删除确认令牌（预览接口使用）。"""

        return self._issue_confirm_token(ids, force_approved=force_approved)

    def verify_confirm_token(self, confirm_token: str | None, ids: list[str], *, force_approved: bool = False) -> None:
        """校验删除确认令牌：一次性、绑定作品 ID 集合、10 分钟过期。"""

        token = str(confirm_token or "").strip()
        normalized = frozenset(self._normalize_ids(ids))
        if not token:
            raise WorksDeleteError("删除需要确认令牌：请先获取删除预览确认后再删除。")
        now = time.time()
        with self._confirm_lock:
            self._prune_confirm_tokens(now)
            record = self._confirm_tokens.get(token)
        if record is None:
            raise WorksDeleteError("确认令牌无效或已过期，请重新确认删除。")
        if frozenset(record.get("ids") or ()) != normalized:
            raise WorksDeleteError("确认令牌与要删除的作品不一致，请重新确认。")
        if force_approved and not record.get("force_approved"):
            raise WorksApprovedDeleteBlocked("删除包含定稿资产，请在删除预览中明确确认后再试。")

    def preview_delete(self, ids: list[str], *, force_approved: bool = False) -> dict[str, Any]:
        """删除前汇总 + 签发绑定本次 ID 集合的一次性 confirm_token。

        含定稿角色/资产的漫剧默认 ``requires_approved_confirm=True``；只有调用方显式传
        ``force_approved=True``（桌面端要求额外勾选/输入确认）才会签发允许强删的令牌。
        """

        normalized = self._normalize_ids(ids)
        entries: list[dict[str, Any]] = []
        needs_approved = False
        for category_items in self.list_works().values():
            entries.extend(category_items)
        by_id = {str(item.get("id")): item for item in entries}
        selected: list[dict[str, Any]] = []
        blocked_approved: list[str] = []
        for work_id in normalized:
            item = by_id.get(work_id)
            if item is None:
                continue
            meta = item.get("meta") or {}
            approved = bool(meta.get("has_approved")) if item.get("kind") == "drama" else False
            if approved:
                needs_approved = True
                if not force_approved:
                    blocked_approved.append(str(item.get("title") or work_id))
            selected.append(
                {
                    "id": work_id,
                    "kind": item.get("kind"),
                    "title": item.get("title"),
                    "file_count": int(item.get("file_count") or 0),
                    "size_bytes": int(item.get("size_bytes") or 0),
                    "has_approved": approved,
                }
            )
        token = self._issue_confirm_token(normalized, force_approved=bool(force_approved) or not needs_approved)
        return {
            "items": selected,
            "total_files": sum(int(i["file_count"]) for i in selected),
            "total_bytes": sum(int(i["size_bytes"]) for i in selected),
            "has_approved": needs_approved,
            "requires_approved_confirm": needs_approved and not force_approved,
            "blocked_approved_titles": blocked_approved,
            "confirm_token": token,
            "expires_in_seconds": int(self._CONFIRM_TTL_SECONDS),
        }

    # ------------------------------------------------------------- 删除
    def delete_work(
        self, work_id: str, *, confirm_token: str | None = None, force_approved: bool = False
    ) -> dict[str, Any]:
        """删除单个作品；必须携带 :meth:`preview_delete` 签发的确认令牌。"""

        return self.delete_works([work_id], confirm_token=confirm_token, force_approved=force_approved)

    def delete_works(
        self,
        ids: list[str],
        *,
        confirm_token: str | None = None,
        force_approved: bool = False,
    ) -> dict[str, Any]:
        """按类型清理作品记录与产物文件（要求预览确认令牌）。

        返回 ``deleted``（成功删除的 id）、``freed_bytes``、``removed_files``、
        ``warnings``（越界 / 缺失 / 接口不可用等安全跳过项）。
        """

        normalized = self._normalize_ids(ids)
        self.verify_confirm_token(confirm_token, normalized, force_approved=force_approved)
        if not force_approved:
            approved_titles: list[str] = []
            for work_id in normalized:
                prefix, _, payload = work_id.partition(":")
                if prefix != "drama":
                    continue
                drama = self._drama_service()
                preview_fn = getattr(drama, "project_delete_preview", None) if drama is not None else None
                if callable(preview_fn):
                    try:
                        dp = preview_fn(payload)
                    except Exception:  # noqa: BLE001
                        continue
                    if dp.get("has_approved"):
                        approved_titles.append(str(dp.get("title") or payload))
            if approved_titles:
                raise WorksApprovedDeleteBlocked(
                    "以下漫剧含定稿角色/资产，默认阻断删除："
                    + "、".join(approved_titles)
                    + "。请明确二次确认后再删除。"
                )
        with self._confirm_lock:
            # 一次性令牌：校验通过后立即失效（失败路径不消费，便于重试）。
            token = str(confirm_token or "").strip()
            if token:
                self._confirm_tokens.pop(token, None)

        deleted: list[str] = []
        freed_bytes = 0
        removed_files = 0
        warnings: list[str] = []

        for work_id in normalized:
            work_id = str(work_id or "").strip()
            if not work_id:
                continue
            try:
                prefix, _, payload = work_id.partition(":")
                if prefix == "image":
                    result = self._delete_image(payload, warnings)
                elif prefix == "file":
                    result = self._delete_orphan(payload, warnings)
                elif prefix == "chat":
                    result = self._delete_chat(payload, warnings)
                elif prefix == "drama":
                    result = self._delete_drama(payload, warnings, force_approved=force_approved)
                else:
                    warnings.append(f"无法识别的作品类型：{work_id}")
                    continue
                if result.get("deleted"):
                    deleted.append(work_id)
                    freed_bytes += int(result.get("freed_bytes") or 0)
                    removed_files += int(result.get("removed_files") or 0)
            except Exception as exc:  # noqa: BLE001 - 单项失败不影响其余
                logger.warning("删除作品失败 %s：%s", work_id, exc)
                warnings.append(f"{work_id} 删除失败：{exc}")

        return {
            "deleted": deleted,
            "freed_bytes": freed_bytes,
            "removed_files": removed_files,
            "warnings": warnings,
        }

    def _delete_image(self, generation_id: str, warnings: list[str]) -> dict[str, Any]:
        out_dir = self._workbench_dir()
        get_gen = getattr(self.c.store, "get_generation", None)
        delete_gen = getattr(self.c.store, "delete_generation", None)
        generation = None
        if callable(get_gen):
            generation = get_gen(generation_id)
        files: list[Path] = []
        if generation is not None:
            for image in self._images_from_output(generation.get("output")):
                path = _safe_child(out_dir, str(image["filename"]))
                if path is None:
                    warnings.append(f"越界路径已跳过：{image['filename']}")
                elif path.is_file():
                    files.append(path)
        freed = 0
        removed = 0
        for path in files:
            with _suppress_oserror():
                freed += path.stat().st_size
                path.unlink()
                removed += 1
        if callable(delete_gen):
            delete_gen(generation_id)
        else:
            warnings.append("生成记录删除接口不可用，仅清理了产物文件")
        return {"deleted": True, "freed_bytes": freed, "removed_files": removed}

    def _delete_orphan(self, digest: str, warnings: list[str]) -> dict[str, Any]:
        out_dir = self._workbench_dir()
        target: Path | None = None
        for path in sorted(out_dir.iterdir()):
            if path.is_symlink() or not path.is_file():
                continue
            if _content_sha12(path) == digest:
                target = path
                break
        if target is None:
            warnings.append("孤儿图片已不存在，跳过")
            return {"deleted": False, "freed_bytes": 0, "removed_files": 0}
        freed = 0
        with _suppress_oserror():
            freed += target.stat().st_size
            target.unlink()
        return {"deleted": True, "freed_bytes": freed, "removed_files": 1}

    def _delete_chat(self, session_id: str, warnings: list[str]) -> dict[str, Any]:
        delete_session = getattr(self.c.store, "delete_chat_session", None)
        if not callable(delete_session):
            warnings.append("会话删除接口不可用")
            return {"deleted": False, "freed_bytes": 0, "removed_files": 0}
        ok = bool(delete_session(session_id))
        if not ok:
            warnings.append("会话记录已不存在，跳过")
        return {"deleted": ok, "freed_bytes": 0, "removed_files": 0}

    def _delete_drama(self, project_id: str, warnings: list[str], *, force_approved: bool = False) -> dict[str, Any]:
        drama = self._drama_service()
        if drama is None:
            warnings.append("漫剧服务不可用")
            return {"deleted": False, "freed_bytes": 0, "removed_files": 0}
        delete_project = getattr(drama, "delete_project", None)
        if not callable(delete_project):
            warnings.append("漫剧项目删除接口不可用")
            return {"deleted": False, "freed_bytes": 0, "removed_files": 0}

        store = getattr(drama, "store", None)
        project_dir = None
        if store is not None:
            project_dir_fn = getattr(store, "project_dir", None)
            if callable(project_dir_fn):
                project_dir = Path(project_dir_fn(project_id))
        freed = 0
        removed = 0
        if project_dir is not None and project_dir.is_dir():
            freed, removed, _ = _walk_stats(project_dir)
        try:
            # 本层已校验一次性 confirm_token；为漫剧服务签发它自己的服务层令牌，
            # 让直接进程内调用也统一经过 DramaService 的确认守卫。
            issue_token = getattr(drama, "issue_delete_token", None)
            drama_token = (
                issue_token(project_id, force_approved=bool(force_approved)) if callable(issue_token) else None
            )
            delete_project(
                project_id,
                confirm_approved=bool(force_approved),
                confirm_token=drama_token,
            )
        except TypeError:
            delete_project(project_id)
        # 兜底：若服务自身未清理目录，在校验归属后手动删除。
        if project_dir is not None and project_dir.is_dir():
            root = Path(getattr(store, "root", project_dir.parent))
            try:
                project_dir.resolve(strict=False).relative_to(root.resolve(strict=False))
                shutil.rmtree(project_dir, ignore_errors=True)
            except ValueError:
                warnings.append("漫剧目录越出根目录，未手动删除")
        return {"deleted": True, "freed_bytes": freed, "removed_files": removed}

    # ------------------------------------------------------------- 导出索引
    def export_index(self) -> dict[str, Any]:
        """可序列化的作品索引，供备份 / 将来云同步使用（不含大二进制）。"""

        works = self.list_works()
        index: dict[str, Any] = {
            "exported_at": _now_iso(),
            "categories": {},
        }
        for category, items in works.items():
            index["categories"][category] = [
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "title": item["title"],
                    "created_at": item["created_at"],
                    "updated_at": item["updated_at"],
                    "size_bytes": item["size_bytes"],
                    "file_count": item["file_count"],
                    "detail": item["detail"],
                    "meta": item["meta"],
                }
                for item in items
            ]
        return index


class _suppress_oserror:
    """上下文管理器：吞掉 OSError 并交由调用方记录 warning。"""

    def __enter__(self) -> _suppress_oserror:
        return self

    def __exit__(self, exc_type: object, exc: object, _tb: object) -> bool:
        return isinstance(exc, OSError)
