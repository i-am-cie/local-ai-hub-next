"""Configuration / model-registry backup export, validation and safe restore.

Semantics:
- Export produces a JSON-serializable bundle; sensitive secrets are redacted and
  absolute paths are anonymized unless ``redact=False``.
- Import is additive only: existing records are upserted by ``uid``; records
  missing from the bundle are never deleted. A snapshot of the current settings
  and database is taken under ``<data_dir>/backups/<timestamp>/`` before anything
  is written. Invalid bundles are rejected without touching live data.
"""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from local_ai_hub.fsutil import atomic_write_json, redact_url_userinfo
from local_ai_hub.lifecycle.config import APP_VERSION
from local_ai_hub.lifecycle.services.settings_service import DEFAULT_SETTINGS, SettingsError, SettingsService

SCHEMA_VERSION = 1
BUNDLE_KIND = "local-ai-hub-backup"
MAX_BUNDLE_BYTES = 5 * 1024 * 1024
MAX_RECORDS = 5000

#: Keys holding local filesystem paths, anonymized to basenames when redacted.
_PATH_KEYS = {"models_dir", "comfyui_dir", "install_path", "python_exe"}
#: Model record fields kept in the bundle (restore-relevant).
_RECORD_FIELDS = (
    "uid",
    "model_id",
    "name",
    "category",
    "source",
    "runtime",
    "runtime_model",
    "status",
    "endpoint",
    "port",
    "install_path",
    "size_gb",
    "metadata",
)
_REDACTED_MARKER = "***"
_INSTALLED_STATUSES = {"installed", "discovered", "available", "stopped"}


class BackupError(ValueError):
    """Invalid backup bundle or restore operation (Chinese, actionable message)."""


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    if lowered in {"api_key", "token", "access_key", "auth_token", "client_secret", "secret_key"}:
        return True
    if lowered.endswith("_token") or lowered.endswith("_secret"):
        return True
    return "password" in lowered or "secret" in lowered


def _basename(path: Any) -> str:
    if not isinstance(path, str) or not path.strip():
        return ""
    return Path(path.replace("\\", "/")).name


def _redact_value(value: Any, key: str, *, redact: bool) -> Any:
    if not redact:
        return value
    if isinstance(value, dict):
        return {k: _redact_value(v, k, redact=redact) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, key, redact=redact) for item in value]
    if isinstance(value, str) and "proxy" in str(key).lower():
        return redact_url_userinfo(value)
    if isinstance(value, str) and key in _PATH_KEYS:
        return _basename(value)
    if _is_sensitive(key):
        return _REDACTED_MARKER if value not in (None, "") else ""
    return value


def _atomic_write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return atomic_write_json(path, data, private=True)


class BackupService:
    """Export / validate / restore settings and model registry snapshots."""

    def __init__(self, paths: Any, settings: Any, store: Any, container: Any = None) -> None:
        self.paths = paths
        self.settings = settings
        self.store = store
        self._container = container
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ export
    def export_bundle(
        self,
        redact: bool = True,
        *,
        include_drama: bool = True,
        include_works: bool = True,
    ) -> dict[str, Any]:
        settings_data = copy.deepcopy(self.settings.get())
        records = []
        for record in self.store.list_models():
            clean = {field: record.get(field) for field in _RECORD_FIELDS}
            if redact:
                clean = {field: _redact_value(value, field, redact=redact) for field, value in clean.items()}
            records.append(clean)
        skills = [
            {
                "id": str(skill.get("id") or ""),
                "name": str(skill.get("name") or ""),
                "enabled": bool(skill.get("enabled")),
            }
            for skill in self._container_skills()
        ]
        drama_projects = self._export_drama_projects() if include_drama else {}
        works_index = self._export_works_index() if include_works else {}
        bundle = {
            "schema_version": SCHEMA_VERSION,
            "kind": BUNDLE_KIND,
            "app_version": APP_VERSION,
            "exported_at": _now_iso(),
            "redacted": redact,
            "settings": _redact_value(settings_data, "", redact=redact),
            "model_records": records,
            "skills": skills,
            "drama_projects": drama_projects,
            "works_index": works_index,
            "meta": {
                "records": len(records),
                "skills": len(skills),
                "drama_projects": len(drama_projects),
                "works_entries": sum(len(cat) for cat in works_index.get("categories", {}).values())
                if isinstance(works_index, dict)
                else 0,
                "redacted": redact,
            },
        }
        self._record_backup_time()
        return bundle

    def _export_drama_projects(self) -> dict[str, Any]:
        """导出漫剧项目的元数据 / 角色 / 分集 / 任务摘要（不含大二进制）。"""

        drama = getattr(self._container, "drama", None)
        store = getattr(drama, "store", None)
        if store is None:
            return {}
        projects: dict[str, Any] = {}
        try:
            for project_id in store.project_ids():
                try:
                    project = store.load_project(project_id)
                except Exception:  # noqa: BLE001 - 单个项目损坏不影响整体导出
                    continue
                projects[str(project_id)] = copy.deepcopy(project)
        except Exception:  # noqa: BLE001
            return {}
        return projects

    def _export_works_index(self) -> dict[str, Any]:
        works = getattr(self._container, "works", None)
        if works is None or not callable(getattr(works, "export_index", None)):
            return {}
        try:
            return works.export_index()
        except Exception:  # noqa: BLE001
            return {}

    def _container_skills(self) -> list[dict[str, Any]]:
        if self._container is None:
            return []
        try:
            return list(self._container.skills.list_skills())
        except Exception:  # noqa: BLE001 - skill snapshot is optional
            return []

    def export_to_file(
        self,
        path: Path | str,
        redact: bool = True,
        *,
        include_drama: bool = True,
        include_works: bool = True,
    ) -> Path:
        bundle = self.export_bundle(redact=redact, include_drama=include_drama, include_works=include_works)
        target = Path(path).expanduser()
        written = _atomic_write_json(target, bundle)
        self._record_backup_time()
        return written

    def _record_backup_time(self) -> None:
        """在 settings 中记录 ``backup.last_backup_at``。"""

        stamp = _now_iso()
        try:
            updater = getattr(self.settings, "update", None)
            if callable(updater):
                updater({"backup": {"last_backup_at": stamp}})
                return
        except (SettingsError, OSError, ValueError):
            pass
        try:
            settings_file = Path(self.paths.settings_file)
            current: dict[str, Any] = {}
            if settings_file.exists():
                current = json.loads(settings_file.read_text(encoding="utf-8"))
            current.setdefault("backup", {})["last_backup_at"] = stamp
            _atomic_write_json(settings_file, current)
        except OSError:
            # 记录时间失败不阻断备份本身；下次导出再补。
            pass

    def last_backup_at(self) -> str | None:
        settings_file = Path(self.paths.settings_file)
        try:
            data = json.loads(settings_file.read_text(encoding="utf-8"))
            return str((data.get("backup") or {}).get("last_backup_at") or "") or None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    # ----------------------------------------------------------------- validate
    def validate_bundle(self, data: Any) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []

        if not isinstance(data, dict):
            return {"valid": False, "errors": ["备份文件根节点必须是 JSON 对象"], "warnings": [], "summary": {}}

        kind = data.get("kind")
        if kind != BUNDLE_KIND:
            errors.append(f"备份类型不匹配：期望 {BUNDLE_KIND}，实际 {kind!r}")

        version = data.get("schema_version")
        if not isinstance(version, int):
            errors.append("schema_version 必须是整数")
        elif version > SCHEMA_VERSION:
            errors.append(f"备份格式版本 {version} 高于当前应用支持的 {SCHEMA_VERSION}，请升级应用后再导入")
        elif version < SCHEMA_VERSION:
            warnings.append(f"备份为旧格式版本 {version}，将按兼容规则尽量导入")

        settings = data.get("settings")
        if settings is None:
            warnings.append("备份中没有 settings 段，将只恢复模型登记")
        elif not isinstance(settings, dict):
            errors.append("settings 段必须是对象")
        else:
            self._validate_settings(settings, errors, warnings)

        records = data.get("model_records")
        if records is None:
            warnings.append("备份中没有 model_records 段，将只恢复配置")
        elif not isinstance(records, list):
            errors.append("model_records 必须是数组")
        else:
            if len(records) > MAX_RECORDS:
                errors.append(f"模型登记记录数 {len(records)} 超过上限 {MAX_RECORDS}")
            for idx, record in enumerate(records):
                if not isinstance(record, dict):
                    errors.append(f"model_records[{idx}] 必须是对象")
                    continue
                uid = record.get("uid")
                if not isinstance(uid, str) or not uid.strip():
                    errors.append(f"model_records[{idx}] 缺少有效的 uid")
                if "name" in record and not isinstance(record["name"], str):
                    errors.append(f"model_records[{idx}].name 必须是字符串")

        raw_text = json.dumps(data, ensure_ascii=False)
        if len(raw_text.encode("utf-8")) > MAX_BUNDLE_BYTES:
            errors.append("备份文件体积超过 5 MB 上限")

        summary = {
            "records": len(records) if isinstance(records, list) else 0,
            "has_settings": isinstance(settings, dict),
            "bytes": len(raw_text.encode("utf-8")),
        }
        return {"valid": not errors, "errors": errors, "warnings": warnings, "summary": summary}

    def _validate_settings(self, settings: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
        allowed = set(DEFAULT_SETTINGS.keys())
        for key, value in settings.items():
            if key not in allowed:
                errors.append(f"settings 包含未知段：{key}")
                continue
            if not isinstance(value, dict) and key != "mode":
                errors.append(f"settings.{key} 必须是对象")
        # Reuse the real validation rules without writing to the live settings file.
        probe = SettingsService(Path(tempfile.gettempdir()) / "lah-backup-probe.json")
        try:
            probe._validate_patch(copy.deepcopy(settings), copy.deepcopy(DEFAULT_SETTINGS))
        except SettingsError as exc:
            errors.append(f"settings 校验未通过：{exc}")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"settings 校验器异常：{type(exc).__name__}: {exc}")

    # --------------------------------------------------------------- preview
    def preview_import(self, data: Any) -> dict[str, Any]:
        validation = self.validate_bundle(data)
        if not validation["valid"]:
            raise BackupError("；".join(validation["errors"]) or "备份文件无效")

        settings = data.get("settings") or {}
        records = data.get("model_records") or []
        existing = {rec["uid"]: rec for rec in self.store.list_models() if rec.get("uid")}

        settings_sections = sorted(settings.keys()) if isinstance(settings, dict) else []
        to_add: list[str] = []
        to_update: list[str] = []
        for record in records:
            uid = str(record.get("uid") or "")
            if uid in existing:
                to_update.append(uid)
            else:
                to_add.append(uid)

        changes = {
            "settings_sections": settings_sections,
            "records_added": to_add,
            "records_updated": to_update,
            "records_total": len(records),
        }
        return {
            "valid": True,
            "errors": [],
            "warnings": validation["warnings"],
            "changes": changes,
        }

    # --------------------------------------------------------------- restore
    def import_bundle(self, data: Any, *, dry_run: bool = False) -> dict[str, Any]:
        preview = self.preview_import(data)
        if dry_run:
            return {**preview, "dry_run": True, "imported": None, "backup_dir": None}

        settings = data.get("settings") or {}
        records = data.get("model_records") or []

        with self._lock:
            backup_dir = self._snapshot_before_restore()
            warnings: list[str] = list(preview["warnings"])

            imported_settings = self._restore_settings(settings, warnings)
            added, updated = self._restore_records(records)
            drama_added, drama_skipped = self._restore_drama_projects(data.get("drama_projects") or {}, warnings)

        return {
            "dry_run": False,
            "imported": {
                "settings_sections": imported_settings,
                "records_added": added,
                "records_updated": updated,
                "records_total": len(records),
                "drama_projects_added": drama_added,
                "drama_projects_skipped": drama_skipped,
            },
            "backup_dir": str(backup_dir),
            "warnings": warnings,
        }

    def _restore_drama_projects(self, projects: dict[str, Any], warnings: list[str]) -> tuple[int, int]:
        """幂等导入漫剧项目：已存在的项目跳过，不删除现有数据。"""

        drama = getattr(self._container, "drama", None)
        store = getattr(drama, "store", None)
        if store is None or not isinstance(projects, dict):
            return 0, len(projects) if isinstance(projects, dict) else 0
        added = 0
        skipped = 0
        try:
            existing = set(store.project_ids())
            for project_id, project in projects.items():
                if not isinstance(project, dict):
                    skipped += 1
                    continue
                if str(project_id) in existing:
                    # 保守策略：已有项目不覆盖，避免冲掉本机最新进度。
                    skipped += 1
                    continue
                project = dict(project)
                project["id"] = str(project_id)
                store.save_project(project)
                added += 1
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"漫剧项目导入部分失败：{exc}")
        return added, skipped

    # ------------------------------------------------------------- internals
    def _snapshot_before_restore(self) -> Path:
        backups_dir = Path(self.paths.data_dir) / "backups"
        try:
            backups_dir.mkdir(parents=True, exist_ok=True)
            probe = backups_dir / ".write-test.tmp"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            raise BackupError(f"备份目录不可写，已中止恢复且未改动现有数据：{exc}") from exc

        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        snapshot = backups_dir / stamp
        snapshot.mkdir(parents=True, exist_ok=True)
        for source in (self.paths.settings_file, self.paths.db_path):
            if source.exists():
                shutil.copy2(source, snapshot / source.name)
        db_name = self.paths.db_path.name
        sidecars = (
            self.paths.db_path.with_name(db_name + "-wal"),
            self.paths.db_path.with_name(db_name + "-shm"),
        )
        for sidecar in sidecars:
            if sidecar.exists():
                shutil.copy2(sidecar, snapshot / sidecar.name)
        return snapshot

    def _restore_settings(self, settings: dict[str, Any], warnings: list[str]) -> list[str]:
        if not isinstance(settings, dict) or not settings:
            return []
        current = self.settings.get()
        patch: dict[str, Any] = {}
        skipped_sensitive: list[str] = []

        for section, values in settings.items():
            if section not in DEFAULT_SETTINGS:
                continue
            if section == "mode":
                patch["mode"] = values
                continue
            if not isinstance(values, dict):
                continue
            clean_section: dict[str, Any] = {}
            for key, value in values.items():
                if key not in DEFAULT_SETTINGS.get(section, {}):
                    continue
                current_value = (current.get(section) or {}).get(key)
                # A redacted bundle must never overwrite a real secret with "***" or "".
                if _is_sensitive(key) and value in ("", _REDACTED_MARKER, None) and current_value not in ("", None):
                    skipped_sensitive.append(f"{section}.{key}")
                    continue
                clean_section[key] = value
            if clean_section:
                patch[section] = clean_section

        if skipped_sensitive:
            warnings.append("已保留现有密钥，未被脱敏占位值覆盖：" + "、".join(skipped_sensitive))
        if not patch:
            return []
        try:
            self.settings.update(patch)
        except SettingsError as exc:
            raise BackupError(f"配置恢复被校验拒绝，现有配置未被覆盖：{exc}") from exc
        return sorted(patch.keys())

    def _restore_records(self, records: list[dict[str, Any]]) -> tuple[int, int]:
        existing = {rec["uid"]: rec for rec in self.store.list_models() if rec.get("uid")}
        added = 0
        updated = 0
        for record in records:
            uid = str(record.get("uid") or "").strip()
            if not uid:
                continue
            prior = existing.get(uid)
            merged: dict[str, Any] = dict(prior or {})
            for field in _RECORD_FIELDS:
                if record.get(field) is not None:
                    merged[field] = record[field]
            merged["uid"] = uid
            merged["source"] = str(merged.get("source") or "managed")
            merged["status"] = self._normalize_status(merged, prior)
            if merged.get("metadata") is None:
                merged["metadata"] = {}
            self.store.upsert_model(merged)
            if prior:
                updated += 1
            else:
                added += 1
        return added, updated

    @staticmethod
    def _normalize_status(record: dict[str, Any], existing: dict[str, Any] | None) -> str:
        desired = str(record.get("status") or "").strip()
        if desired == "running":
            # A restored bundle must not resurrect a stale "running" process.
            if existing is None or str(existing.get("status")) != "running":
                return "discovered" if str(record.get("source")) == "discovered" else "installed"
            return "running"
        if desired in _INSTALLED_STATUSES or desired == "available":
            return desired
        return existing.get("status") if existing and existing.get("status") else "stopped"
