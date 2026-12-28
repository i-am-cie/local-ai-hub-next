"""Diagnostics report and configuration/registry backup REST routes.

Router registration (``lifecycle/api/__init__.py``) is owned by the Organizer;
this module only exposes a module-level ``router = APIRouter()`` with paths that
carry no ``/api`` prefix.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from local_ai_hub.lifecycle.api.deps import container_of
from local_ai_hub.lifecycle.services.backup import BackupError, BackupService
from local_ai_hub.lifecycle.services.diagnostics import DiagnosticsService

router = APIRouter()


class BackupExportRequest(BaseModel):
    redact: bool = True
    download: bool = False


def _diagnostics(request: Request) -> DiagnosticsService:
    return DiagnosticsService(container_of(request))


def _backup(request: Request) -> BackupService:
    container = container_of(request)
    return BackupService(container.paths, container.settings, container.store, container=container)


@router.get("/diagnostics", tags=["diagnostics"])
def get_diagnostics(request: Request, refresh: bool = False, quick: bool = False) -> dict[str, Any]:
    """Full structured health report with per-check statuses and hints."""

    return _diagnostics(request).run(refresh=refresh, quick=quick)


@router.get("/diagnostics/summary", tags=["diagnostics"])
def get_diagnostics_summary(request: Request, quick: bool = False) -> dict[str, Any]:
    """Lightweight overview: overall state, counts and one-line check summaries."""

    report = _diagnostics(request).run(quick=quick)
    checks = [
        {"id": check["id"], "title": check["title"], "status": check["status"], "summary": check["summary"]}
        for check in report["checks"]
    ]
    return {"overall": report["overall"], "counts": report["counts"], "checks": checks}


@router.get("/diagnostics/bundle", tags=["diagnostics"])
def export_diagnostics_bundle(request: Request) -> FileResponse:
    """打包脱敏诊断报告 + 日志尾部 + 系统摘要为 zip 供下载。"""

    service = _diagnostics(request)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    target = Path(service._paths.data_dir) / "backups" / f"diagnostics-{stamp}.zip"
    service.export_bundle_zip(target)
    return FileResponse(
        target,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="diagnostics-{stamp}.zip"'},
    )


@router.post("/backup/export", tags=["backup"])
def export_backup(request: Request, body: BackupExportRequest) -> Response:
    bundle = _backup(request).export_bundle(redact=body.redact)
    if not body.download:
        return JSONResponse(bundle)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    body_text = json.dumps(bundle, ensure_ascii=False, indent=2)
    return Response(
        content=body_text,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="local-ai-hub-backup-{stamp}.json"'},
    )


@router.post("/backup/validate", tags=["backup"])
def validate_backup(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    return _backup(request).validate_bundle(body)


@router.post("/backup/import", tags=["backup"])
def import_backup(request: Request, body: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
    try:
        return _backup(request).import_bundle(body, dry_run=dry_run)
    except BackupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/backup/info", tags=["backup"])
def backup_info(request: Request) -> dict[str, Any]:
    service = _backup(request)
    backups_dir = Path(service.paths.data_dir) / "backups"
    entries: list[dict[str, Any]] = []
    if backups_dir.is_dir():
        for child in sorted(backups_dir.iterdir(), reverse=True):
            if not child.is_dir():
                continue
            files = [item.name for item in child.iterdir() if item.is_file()]
            mtime = datetime.fromtimestamp(child.stat().st_mtime, UTC).isoformat(timespec="seconds")
            entries.append({"name": child.name, "created_at": mtime, "files": files, "file_count": len(files)})
    return {
        "backups_dir": str(backups_dir),
        "backups": entries,
        "last_backup_at": service.last_backup_at(),
    }
