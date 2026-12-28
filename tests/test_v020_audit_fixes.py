"""v0.20.0 audit remediation regression tests (main-controller scope)."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LAH_DISABLE_NETWORK", "1")
os.environ.setdefault("LAH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from local_ai_hub import app_update  # noqa: E402
from local_ai_hub.config import APP_VERSION  # noqa: E402
from local_ai_hub.desktop import motion  # noqa: E402
from local_ai_hub.desktop.pages import external_mcp as external_mcp_page  # noqa: E402
from local_ai_hub.instance import SingleInstanceLock  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths  # noqa: E402
from local_ai_hub.lifecycle.container import AppContainer  # noqa: E402
from local_ai_hub.lifecycle.main import create_app  # noqa: E402
from local_ai_hub.lifecycle.services.backup import _now_iso as backup_now_iso  # noqa: E402
from local_ai_hub.lifecycle.services.diagnostics import DiagnosticsService  # noqa: E402
from local_ai_hub.lifecycle.services.works import WorksApprovedDeleteBlocked, WorksDeleteError  # noqa: E402
from tests.lifecycle.test_deploy_engine import StubHardwareDetector  # noqa: E402


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    from local_ai_hub.desktop.theme import apply_theme

    app = QApplication.instance() or QApplication(["v020-audit-tests"])
    apply_theme(app)
    return app


def _container(tmp_path: Path) -> AppContainer:
    c = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    c.workbench.comfyui_status = lambda: {"installed": False, "running": False}  # type: ignore[attr-defined]
    return c


def _client(container: AppContainer) -> TestClient:
    app = create_app(container)
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


def _image_work(container: AppContainer, name: str = "pic.png") -> tuple[Path, str]:
    work_dir = container.paths.outputs_dir / "workbench"
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / name
    path.write_bytes(b"\x89PNG\r\n\x1a\ncontent")
    record = container.store.add_generation(
        "qwen-image", "image", "提示词", {"size": "512x512"}, "ok", output={"images": [{"filename": name}]}
    )
    return path, str(record["id"])


# ----------------------------------------------------------------- delete token
def test_delete_requires_one_time_token_bound_to_id_set(tmp_path: Path) -> None:
    c = _container(tmp_path)
    path, _ = _image_work(c)
    work_id = c.works.list_works()["images"][0]["id"]

    with pytest.raises(WorksDeleteError):
        c.works.delete_works([work_id])

    preview = c.works.preview_delete([work_id])
    assert preview["total_files"] == 1
    token = preview["confirm_token"]
    with pytest.raises(WorksDeleteError):
        c.works.delete_works(["image:999"], confirm_token=token)

    result = c.works.delete_works([work_id], confirm_token=token)
    assert result["deleted"] == [work_id]
    assert not path.exists()
    # one-time token cannot be replayed
    with pytest.raises(WorksDeleteError):
        c.works.delete_works([work_id], confirm_token=token)


def test_approved_drama_delete_blocked_then_requires_force_preview(tmp_path: Path) -> None:
    c = _container(tmp_path)
    c.drama.store.save_project(
        {
            "id": "prj_00000001",
            "title": "定稿漫剧",
            "characters": [{"id": "chr_1", "name": "主角", "status": "approved"}],
            "episodes": [],
        }
    )
    work_id = "drama:prj_00000001"
    default_preview = c.works.preview_delete([work_id])
    assert default_preview["has_approved"] is True
    assert default_preview["requires_approved_confirm"] is True
    with pytest.raises(WorksApprovedDeleteBlocked):
        c.works.delete_works([work_id], confirm_token=default_preview["confirm_token"])
    with pytest.raises(WorksApprovedDeleteBlocked):
        c.works.delete_works([work_id], confirm_token=default_preview["confirm_token"], force_approved=True)

    forced = c.works.preview_delete([work_id], force_approved=True)
    assert forced["requires_approved_confirm"] is False
    assert forced["confirm_token"] != default_preview["confirm_token"]
    result = c.works.delete_works([work_id], confirm_token=forced["confirm_token"], force_approved=True)
    assert work_id in result["deleted"]


def test_api_delete_rejects_missing_token_and_accepts_issued_token(tmp_path: Path) -> None:
    c = _container(tmp_path)
    _image_work(c)
    work_id = c.works.list_works()["images"][0]["id"]
    with _client(c) as client:
        missing = client.post("/api/works/delete", json={"ids": [work_id]})
        assert missing.status_code == 400
        preview = client.post("/api/works/delete-preview", json={"ids": [work_id]}).json()
        ok = client.post(
            "/api/works/delete",
            json={"ids": [work_id], "confirm_token": preview["confirm_token"]},
        )
        assert ok.status_code == 200
        assert work_id in ok.json()["deleted"]

        project_id = "prj_00000002"
        c.drama.store.save_project({"id": project_id, "title": "待删漫剧", "episodes": []})
        assert client.delete(f"/api/drama/projects/{project_id}").status_code == 400
        token = client.get(f"/api/drama/projects/{project_id}/delete-preview").json()["confirm_token"]
        deleted = client.delete(f"/api/drama/projects/{project_id}", params={"confirm_token": token})
        assert deleted.status_code == 200 and deleted.json()["removed"] is True


# ----------------------------------------------------------------- diagnostics
def test_diagnostics_bundle_redacts_hostname_and_paths(tmp_path: Path) -> None:
    c = _container(tmp_path)
    try:
        svc = DiagnosticsService(c)
        out = svc.export_bundle_zip(tmp_path / "bundle.zip")
        with zipfile.ZipFile(out) as archive:
            report_text = archive.read("diagnostic-report.json").decode("utf-8")
            system_info = json.loads(archive.read("system-info.json").decode("utf-8"))
        data_dir = str(c.paths.data_dir)
        assert data_dir not in report_text
        assert data_dir not in json.dumps(system_info, ensure_ascii=False)
        assert system_info["hostname"] == "<HOST>"
        assert system_info["hostname_redacted"] is True
        assert "<DATA_DIR>" in report_text or "<ABS_PATH>" in report_text
        checks = json.loads(report_text)["checks"]
        assert any(item["id"] == "code_signing" for item in checks)
    finally:
        c.close()


def test_migrate_fresh_directory_without_db_or_settings_succeeds(tmp_path: Path) -> None:
    source = tmp_path / "fresh"
    source.mkdir()
    (source / "keep.txt").write_text("hello", encoding="utf-8")
    paths = LifecyclePaths.resolve(data_dir=source)
    svc = DiagnosticsService(SimpleNamespace(paths=paths))
    target = tmp_path / "moved"
    result = svc.migrate_data_dir(target, progress_cb=lambda _m: None)
    assert result["verified"] is True
    assert (target / "keep.txt").read_text(encoding="utf-8") == "hello"
    assert result["copied_files"] == 1


# ---------------------------------------------------------------- motion / UI
def test_toast_disable_animations_removes_running_opacity_effect(qapp: QApplication, monkeypatch) -> None:
    from PySide6.QtWidgets import QWidget

    # Headless Windows runners report OS animations disabled; pin motion on so
    # the toast effect path is exercised regardless of host accessibility settings.
    monkeypatch.setattr(motion, "_REDUCED_OVERRIDE", False)
    motion.configure(True, simple=False)
    widget = QWidget()
    widget.show()
    motion.animate_toast_in(widget, QPoint(10, 10))
    assert widget.graphicsEffect() is not None
    motion.configure(False, simple=False)
    qapp.processEvents()
    assert widget.graphicsEffect() is None
    # Re-enabling and calling again leaves at most one live effect.
    motion.configure(True, simple=False)
    motion.animate_toast_in(widget, QPoint(12, 12))
    motion.animate_toast_in(widget, QPoint(14, 14))
    assert widget.graphicsEffect() is not None
    motion.configure(False, simple=False)
    qapp.processEvents()
    assert widget.graphicsEffect() is None
    widget.close()


def test_external_mcp_confirm_fails_closed_without_dialog() -> None:
    page = SimpleNamespace(ctx=SimpleNamespace())
    payload = {"name": "demo", "transport": "http"}
    assert external_mcp_page.ExternalMcpPage._confirm_register(page, payload) is False  # type: ignore[arg-type]


def test_access_overview_declares_privacy_notice(qapp: QApplication, tmp_path: Path) -> None:
    from local_ai_hub.desktop.pages.access_overview import AccessOverviewPage

    c = _container(tmp_path)
    try:
        page = AccessOverviewPage(c, SimpleNamespace(navigate=lambda *a, **k: None))
        page._data = page._collect()
        page._render()
        from PySide6.QtWidgets import QLabel

        texts = "\n".join(label.text() for label in page.findChildren(QLabel))
        assert "隐私与安全提示" in texts and "127.0.0.1" in texts
    finally:
        c.close()


# ------------------------------------------------------------ update / storage
def test_app_update_stale_snapshot_from_old_version_is_invalidated(tmp_path: Path) -> None:
    paths = LifecyclePaths.resolve(data_dir=tmp_path / "data")
    stale_report = {
        "checked_at": "2026-01-01T00:00:00Z",
        "current_version": "0.18.0",
        "outcome": "update_available",
        "update_available": True,
        "latest": {"version": "9.9.9", "tag": "v9.9.9", "update_available": True, "downloadable": True},
        "best_version": "0.18.0",
        "message": "old",
        "sources": [],
        "errors": [],
    }
    app_update.save_update_state(paths, {"last_check": stale_report})
    status = app_update.app_update_status(paths)
    assert status["current_version"] == APP_VERSION
    rewritten = app_update.load_update_state(paths)["last_check"]
    assert rewritten["current_version"] == APP_VERSION
    assert rewritten["best_version"] == APP_VERSION


def test_orphan_file_id_uses_content_sha256_and_backup_uses_z(tmp_path: Path) -> None:
    c = _container(tmp_path)
    work_dir = c.paths.outputs_dir / "workbench"
    work_dir.mkdir(parents=True, exist_ok=True)
    image = work_dir / "orphan.png"
    image.write_bytes(b"\x89PNG orphan-bytes")
    expected = hashlib.sha256(image.read_bytes()).hexdigest()[:12]
    items = c.works.list_works()["images"]
    orphan = next(item for item in items if item["id"].startswith("file:"))
    assert orphan["id"] == f"file:{expected}"
    preview = c.works.preview_delete([orphan["id"]])
    result = c.works.delete_works([orphan["id"]], confirm_token=preview["confirm_token"])
    assert result["deleted"] == [orphan["id"]]
    assert not image.exists()
    assert backup_now_iso().endswith("Z")


def test_single_instance_release_removes_empty_lock_file(tmp_path: Path) -> None:
    lock = SingleInstanceLock(tmp_path)
    assert lock.acquire() is True
    assert lock.lock_file.exists()
    lock.release()
    assert not lock.lock_file.exists()


def test_download_progress_message_includes_eta() -> None:
    from local_ai_hub.lifecycle.deploy.runner import _download_progress_message, format_eta

    message = _download_progress_message("model.gguf", 2 * 1024 * 1024, 8 * 1024 * 1024, 1024 * 1024, eta_seconds=42)
    assert "剩余约" in message
    assert format_eta(42) in message
    assert format_eta(None) == ""
