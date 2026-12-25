"""v0.20.0 tests: approved-character/asset deletion guard (P1-3/P1-4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.drama.models import DramaError
from local_ai_hub.drama.service import DramaService


class _WB:
    def comfyui_status(self) -> dict[str, Any]:
        return {"installed": False, "running": False, "root": "", "workflows": [], "models": []}

    def list_models(self) -> list[dict[str, Any]]:
        return []


class _Container:
    workbench = _WB()
    paths = None


def _service(tmp_path: Path) -> DramaService:
    return DramaService(container=_Container(), data_dir=tmp_path / "data")


def _project_with_approved_character(svc: DramaService) -> tuple[str, str]:
    project = svc.create_project({"title": "删除测试", "genre": "urban-reversal", "logline": "测试项目"})
    pid = project["id"]
    character = svc.upsert_character(pid, {"name": "温以", "role": "lead"})
    svc.approve_character(pid, character["id"], approved=True)
    return pid, character["id"]


def test_delete_blocked_when_character_approved(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid, _cid = _project_with_approved_character(svc)

    with pytest.raises(DramaError, match="定稿"):
        svc.delete_project(pid)

    # 项目仍在
    preview = svc.project_delete_preview(pid)
    assert preview["has_approved"] is True
    assert preview["characters_approved"] == 1
    assert preview["assets_approved"] == 0


def test_delete_blocked_when_asset_approved(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    project = svc.create_project({"title": "资产定稿", "genre": "urban-reversal", "logline": "测试"})
    pid = project["id"]
    asset = svc.upsert_asset(pid, {"name": "街角书店", "kind": "scene"})
    svc.approve_asset(pid, asset["id"], approved=True)

    with pytest.raises(DramaError, match="定稿"):
        svc.delete_project(pid)

    preview = svc.project_delete_preview(pid)
    assert preview["has_approved"] is True
    assert preview["assets_approved"] == 1


def test_delete_passes_with_approval_and_token(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid, _cid = _project_with_approved_character(svc)

    token = svc.issue_delete_token(pid, force_approved=True)
    removed = svc.delete_project(pid, confirm_approved=True, confirm_token=token)
    assert removed is True
    with pytest.raises(DramaError):
        svc.project_delete_preview(pid)
    # 一次性令牌：消费后不能复用（项目已删除，后续调用被拒绝）。
    with pytest.raises(DramaError):
        svc.delete_project(pid, confirm_approved=True, confirm_token=token)


def test_delete_plain_project_requires_token(tmp_path: Path) -> None:
    """进程内直接调用也必须带服务层确认令牌，不能用 confirm_approved 绕过。"""
    svc = _service(tmp_path)
    project = svc.create_project({"title": "草稿项目", "genre": "", "logline": ""})
    pid = project["id"]
    with pytest.raises(DramaError, match="confirm_token"):
        svc.delete_project(pid)
    with pytest.raises(DramaError, match="confirm_token"):
        svc.delete_project(pid, confirm_approved=True)
    assert svc.project_delete_preview(pid)["project_id"] == pid

    token = svc.issue_delete_token(pid)
    assert svc.delete_project(pid, confirm_token=token) is True


def test_delete_rejects_wrong_project_and_non_force_token(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    pid, _cid = _project_with_approved_character(svc)
    other = svc.create_project({"title": "另一个项目", "genre": "", "logline": ""})["id"]

    wrong = svc.issue_delete_token(other)
    with pytest.raises(DramaError, match="不匹配"):
        svc.delete_project(pid, confirm_approved=True, confirm_token=wrong)
    # 未包含定稿确认的令牌不能删除定稿项目。
    weak = svc.issue_delete_token(pid, force_approved=False)
    with pytest.raises(DramaError, match="定稿"):
        svc.delete_project(pid, confirm_approved=True, confirm_token=weak)
    # 失败路径不消费令牌；仍需单独签发的 force 令牌才能完成删除。
    assert (
        svc.delete_project(pid, confirm_approved=True, confirm_token=svc.issue_delete_token(pid, force_approved=True))
        is True
    )


def test_delete_preview_reports_approved_counts(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    project = svc.create_project({"title": "混合定稿", "genre": "urban-reversal", "logline": "测试"})
    pid = project["id"]
    character = svc.upsert_character(pid, {"name": "温以", "role": "lead"})
    svc.approve_character(pid, character["id"], approved=True)
    asset = svc.upsert_asset(pid, {"name": "奶茶", "kind": "prop"})
    svc.approve_asset(pid, asset["id"], approved=True)

    preview = svc.project_delete_preview(pid)
    assert preview["has_approved"] is True
    assert preview["characters_approved"] == 1
    assert preview["assets_approved"] == 1
