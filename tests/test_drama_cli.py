"""Coverage for the argparse-based drama CLI handlers.

The public `local-ai-hub drama ...` entry point is a thin wrapper around
`drama_cli.cmd_drama`; these tests drive the real handlers against a temporary
DramaService so command formatting, error messages and import/export files stay
usable without a ComfyUI install.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub import drama_cli
from local_ai_hub.drama import DramaError, DramaService


@pytest.fixture()
def run(tmp_path: Path) -> Callable[..., int]:
    parser = argparse.ArgumentParser(prog="local-ai-hub-test")
    sub = parser.add_subparsers(dest="command", required=True)
    drama_cli.register(sub)

    def _run(*argv: str) -> int:
        args = parser.parse_args(["drama", *argv])
        args.data_dir = str(tmp_path)
        return drama_cli.cmd_drama(args)

    return _run


def _json_out(capsys: pytest.CaptureFixture[str]) -> Any:
    captured = capsys.readouterr().out
    return json.loads(captured)


def test_cli_helpers_parse_stages_and_json_files(tmp_path: Path) -> None:
    assert drama_cli._parse_stages(None) is None
    assert drama_cli._parse_stages("  ") is None
    assert drama_cli._parse_stages("script，whitebox, video") == ["script", "whitebox", "video"]

    with pytest.raises(DramaError, match="文件不存在"):
        drama_cli._read_json_file(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    with pytest.raises(DramaError, match="不是合法 JSON"):
        drama_cli._read_json_file(str(bad))
    target = drama_cli._write_json_file(str(tmp_path / "nested" / "out.json"), {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_cli_project_lifecycle_and_reports(
    run: Callable[..., int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("list") == 0
    assert "暂无漫剧项目" in capsys.readouterr().out
    assert run("list", "--json") == 0
    assert _json_out(capsys)["projects"] == []

    assert (
        run("create", "--title", "夜归", "--genre", "urban-reversal", "--premise", "末班车对峙", "--episodes", "1") == 0
    )
    assert "已创建项目" in capsys.readouterr().out
    assert run("create", "--json", "--title", "空项目") == 0
    payload = _json_out(capsys)
    project_id = payload["project"]["id"]
    assert payload["project"]["title"] == "空项目"
    assert run("create", "--title", "待选题材") == 0
    assert "尚未选择题材" in capsys.readouterr().out

    assert run("list") == 0
    assert "共" in capsys.readouterr().out
    assert run("show", project_id) == 0
    assert "镜头" in capsys.readouterr().out
    assert run("show", project_id, "--json") == 0
    assert _json_out(capsys)["project"]["id"] == project_id
    assert run("checklist", project_id) == 0
    assert "成片清单" in capsys.readouterr().out
    assert run("checklist", project_id, "--json") == 0
    assert _json_out(capsys)["title"] == "空项目"

    assert run("tasks") == 0
    assert "暂无任务记录" in capsys.readouterr().out
    assert run("tasks", "--json") == 0
    assert _json_out(capsys)["tasks"] == []
    assert run("logs", project_id) == 0
    assert "创建空白项目" in capsys.readouterr().out
    assert run("logs", project_id, "--json") == 0
    assert "logs" in _json_out(capsys)

    export_path = tmp_path / "project-pack.json"
    assert run("export", project_id, "--output", str(export_path)) == 0
    assert "已导出项目包" in capsys.readouterr().out
    assert run("export", project_id) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "空项目"
    assert run("import", str(export_path), "--overwrite") == 0
    assert "已导入项目" in capsys.readouterr().out
    assert run("import", str(export_path), "--overwrite", "--json") == 0
    assert _json_out(capsys)["project"]["title"] == "空项目"

    assert run("capabilities", "--json") == 0
    assert "offline_mode" in _json_out(capsys)
    assert run("capabilities") == 0
    assert "漫剧能力探测" in capsys.readouterr().out


def test_cli_templates_and_genres(run: Callable[..., int], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("templates") == 0
    assert capsys.readouterr().out
    assert run("templates", "--kind", "genres") == 0
    assert "模板类型" in capsys.readouterr().out
    assert run("templates", "--json") == 0
    assert _json_out(capsys)

    pack_path = tmp_path / "templates.json"
    assert run("templates-export", "--output", str(pack_path)) == 0
    assert "已导出模板包" in capsys.readouterr().out
    assert pack_path.is_file()
    assert run("templates-export", "--kinds", "genres") == 0
    assert capsys.readouterr().out
    assert run("templates-import", str(pack_path), "--overwrite") == 0
    assert "已导入模板" in capsys.readouterr().out
    assert run("templates-import", str(pack_path), "--overwrite", "--json") == 0
    assert "imported" in _json_out(capsys)

    assert run("genres") == 0
    assert "题材" in capsys.readouterr().out
    assert run("genres", "--kind", "builtin") == 0
    assert "内置题材" in capsys.readouterr().out
    assert run("genres", "--kind", "custom") == 0
    assert "自定义题材" in capsys.readouterr().out
    assert run("genres", "--json") == 0
    genres = _json_out(capsys)
    assert genres["builtin_count"] >= 1

    assert run("genre-create", "--name", "测试题材", "--base-genre", "urban-reversal") == 0
    assert "已新增自定义题材" in capsys.readouterr().out
    assert run("genre-create", "--name", "副本题材", "--base-genre", "urban-reversal", "--json") == 0
    custom_id = _json_out(capsys)["genre"]["id"]
    assert run("genre-update", custom_id, "--description", "新简介", "--tags", "悬疑,短剧", "--json") == 0
    assert _json_out(capsys)["genre"]["id"] == custom_id
    assert run("genre-save-as", custom_id, "--name", "另存题材", "--json") == 0
    assert _json_out(capsys)["genre"]["name"] == "另存题材"
    assert run("genre-delete", custom_id, "--json") == 0
    assert _json_out(capsys)["removed"] is True

    assert run("create", "--json", "--title", "题材项目") == 0
    project_id = _json_out(capsys)["project"]["id"]
    assert run("apply-genre", project_id, "--genre", "urban-reversal", "--mode", "replace", "--json") == 0
    assert _json_out(capsys)["project"]["id"] == project_id
    assert run("apply-genre", project_id, "--genre", "urban-reversal", "--mode", "fill") == 0
    assert "已应用题材" in capsys.readouterr().out


def test_cli_validation_errors(tmp_path: Path) -> None:
    service = DramaService(data_dir=tmp_path)
    ns = argparse.Namespace

    with pytest.raises(DramaError, match="show 需要"):
        drama_cli._cmd_show(service, ns(target=None, json=False))
    with pytest.raises(DramaError, match="continue 需要"):
        drama_cli._cmd_continue(service, ns(target=None, stages=None, force=False, idempotency_key=None, json=False))
    with pytest.raises(DramaError, match="shot 需要"):
        drama_cli._cmd_shot(service, ns(target="p", shot_id=None, stages=None, force=False, json=False))
    with pytest.raises(DramaError, match="rerun-failed 需要"):
        drama_cli._cmd_rerun_failed(service, ns(target=None, stages=None, idempotency_key=None, json=False))
    with pytest.raises(DramaError, match="checklist 需要"):
        drama_cli._cmd_checklist(service, ns(target=None, json=False))
    with pytest.raises(DramaError, match="export 需要"):
        drama_cli._cmd_export(service, ns(target=None, output=None))
    with pytest.raises(DramaError, match="import 需要"):
        drama_cli._cmd_import(service, ns(target=None, overwrite=False, json=False))
    with pytest.raises(DramaError, match="logs 需要"):
        drama_cli._cmd_logs(service, ns(target=None, limit=50, json=False))
    with pytest.raises(DramaError, match="templates-import 需要"):
        drama_cli._cmd_templates_import(service, ns(target=None, overwrite=False, json=False))
    with pytest.raises(DramaError, match="genre-create 需要"):
        drama_cli._cmd_genre_create(service, ns(name=None, json=False))
    with pytest.raises(DramaError, match="genre-update 需要"):
        drama_cli._cmd_genre_update(service, ns(target=None, name=None, json=False))
    with pytest.raises(DramaError, match="至少提供一个"):
        drama_cli._cmd_genre_update(service, ns(target="x", name=None, json=False))
    with pytest.raises(DramaError, match="genre-delete 需要"):
        drama_cli._cmd_genre_delete(service, ns(target=None, json=False))
    with pytest.raises(DramaError, match="genre-save-as 需要"):
        drama_cli._cmd_genre_save_as(service, ns(target=None, name=None, json=False))
    with pytest.raises(DramaError, match="apply-genre 需要"):
        drama_cli._cmd_apply_genre(service, ns(target=None, json=False))
    with pytest.raises(DramaError, match="未知的漫剧子命令"):
        drama_cli.cmd_drama(ns(action="not-a-command", data_dir=str(tmp_path)))


class _StubService:
    def __init__(self, task: dict[str, Any] | None = None) -> None:
        self.task = task or {
            "id": "t1",
            "kind": "continue",
            "status": "done",
            "progress": {"percent": 50, "message": "进行中"},
            "error": None,
        }
        self.payload: dict[str, Any] = {}

    def create_project(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.payload = payload
        return {"id": "p1", "title": payload.get("title") or "未命名漫剧", "episodes": [{}], "needs_genre": False}

    def get_project(self, project_id: str) -> dict[str, Any]:
        return {"id": project_id, "title": "预览项目", "genre": "urban-reversal"}

    def progress(self, project_id: str) -> dict[str, Any]:
        return {
            "shots_total": 2,
            "shots_done": 0,
            "shots_failed": 0,
            "percent": 0,
            "current_stage": None,
            "stages": {"script": {"label": "剧本", "status": "pending", "done": 0, "total": 1, "percent": 0}},
            "preview_only": True,
        }

    def continue_project(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.task

    def run_shot(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.task

    def rerun_failed(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.task

    def export_checklist(self, project_id: str) -> dict[str, Any]:
        return {
            "title": "预览项目",
            "shots_total": 1,
            "shots_done": 0,
            "shots_failed": 0,
            "percent": 0,
            "episodes": [{"index": 1, "title": "第一集", "shots_done": 0, "shots_total": 1, "duration_sec": 5}],
            "preview_only": True,
        }

    def list_tasks(self, project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return [
            {
                "id": "t1",
                "kind": "continue",
                "project_id": "p1",
                "status": "done",
                "progress": {"percent": 100, "message": "完成"},
            }
        ]

    def project_logs(self, project_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return []


def test_cli_stub_handlers_render_plain_text(capsys: pytest.CaptureFixture[str]) -> None:
    stub = _StubService()
    ns = argparse.Namespace
    assert (
        drama_cli._cmd_create(
            stub, ns(title="T", genre=None, template_id="tpl", premise=None, episodes=None, style_pack="sp", json=False)
        )
        == 0
    )
    assert stub.payload["template_id"] == "tpl" and stub.payload["style_pack"] == "sp"
    assert "已创建项目" in capsys.readouterr().out

    assert drama_cli._cmd_show(stub, ns(target="p1", json=False)) == 0
    assert "占位预览" in capsys.readouterr().out
    assert drama_cli._cmd_checklist(stub, ns(target="p1", json=False)) == 0
    assert "占位预览" in capsys.readouterr().out

    for handler, args in (
        (drama_cli._cmd_continue, ns(target="p1", stages="script", force=False, idempotency_key=None, json=False)),
        (drama_cli._cmd_shot, ns(target="p1", shot_id="s1", stages=None, force=True, json=False)),
        (drama_cli._cmd_rerun_failed, ns(target="p1", stages=None, idempotency_key=None, json=False)),
    ):
        assert handler(stub, args) == 0
        out = capsys.readouterr().out
        assert "任务已提交" in out and "进行中" in out

    error_task = {"id": "t2", "kind": "shot", "status": "failed", "progress": {}, "error": "模型缺失"}
    assert drama_cli._print_task(error_task, as_json=False) == 0
    out = capsys.readouterr().out
    assert "错误：模型缺失" in out

    assert drama_cli._cmd_tasks(stub, ns(project_id_filter="p1", limit=10, json=False)) == 0
    assert "t1" in capsys.readouterr().out
    assert drama_cli._cmd_logs(stub, ns(target="p1", limit=10, json=False)) == 0
    assert "暂无日志" in capsys.readouterr().out


def test_cli_genre_update_and_save_as_plain_text(run: Callable[..., int], capsys: pytest.CaptureFixture[str]) -> None:
    assert run("genre-create", "--name", "文本题材", "--base-genre", "urban-reversal", "--json") == 0
    genre_id = _json_out(capsys)["genre"]["id"]
    assert run("genre-update", genre_id, "--name", "改名题材") == 0
    out = capsys.readouterr().out
    assert "已更新自定义题材：" in out and "改名题材" in out
    assert run("genre-save-as", genre_id, "--name", "另存文本") == 0
    assert "已另存为自定义题材" in capsys.readouterr().out
