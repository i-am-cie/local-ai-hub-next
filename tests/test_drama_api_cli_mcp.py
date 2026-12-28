"""Regression tests for the AI comic-drama (AI 漫剧) REST API, CLI and MCP tools.

Offline / synthetic: hardware is the stub detector, data lives under ``tmp_path``,
``LAH_DISABLE_NETWORK=1`` is set so no real network / model / process is touched.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.cli import main as cli_main
from local_ai_hub.drama.models import DramaStateError
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app

from .lifecycle.test_deploy_engine import StubHardwareDetector

READ_DRAMA_TOOLS = {
    "get_drama_capabilities",
    "list_drama_templates",
    "list_drama_projects",
    "get_drama_project",
    "get_drama_checklist",
    "list_drama_tasks",
    "get_drama_task",
    "export_drama_project",
    "export_drama_template_pack",
    "list_drama_genres",
    "get_drama_genre",
}

WRITE_DRAMA_TOOLS = {
    "create_drama_project",
    "import_drama_project",
    "delete_drama_project",
    "continue_drama_project",
    "rerun_failed_drama_shots",
    "run_drama_shot",
    "update_drama_shot",
    "approve_drama_character",
    "import_drama_template_pack",
    "regenerate_drama_prompts",
    "apply_drama_genre",
    "create_drama_genre",
    "update_drama_genre",
    "delete_drama_genre",
    "save_drama_genre_as_custom",
}


@pytest.fixture
def container(tmp_path, monkeypatch):
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    yield c
    c.close()


@pytest.fixture
def client(container):
    app = create_app(container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as http:
        yield http


def _project_structure(project: dict) -> tuple[list[dict], list[str], list[str]]:
    episodes = project.get("episodes") or []
    shots = [s["id"] for ep in episodes for sc in ep.get("scenes") or [] for s in sc.get("shots") or []]
    characters = [c["id"] for c in project.get("characters") or []]
    return episodes, shots, characters


# --------------------------------------------------------------------- REST
def test_meta_capabilities_and_templates(client):
    meta = client.get("/api/drama/meta").json()
    assert meta["app_version"]
    assert [stage["id"] for stage in meta["stages"]] == [
        "script",
        "assets",
        "whitebox",
        "keyframe",
        "video",
        "voice",
        "upscale",
        "compose",
    ]
    caps = client.get("/api/drama/capabilities").json()
    assert "llm" in caps and "compose" in caps
    templates = client.get("/api/drama/templates").json()
    assert templates["kinds"]
    assert templates["templates"]


def test_template_pack_export_validate_import(client):
    exported = client.post("/api/drama/templates/export", json={}).json()
    assert exported["schema"]
    validated = client.post("/api/drama/templates/validate", json={"data": exported}).json()
    assert validated["valid"] is True
    imported = client.post("/api/drama/templates/import", json={"data": exported, "overwrite": False}).json()
    assert "imported" in imported
    assert "skipped" in imported


def test_adapter_register_and_list(client):
    r = client.post(
        "/api/drama/adapters",
        json={"kind": "llm", "name": "test-adapter", "config": {"base_url": "http://127.0.0.1:9999/v1"}},
    )
    assert r.status_code == 200
    entry = r.json()["adapter"]
    assert entry["kind"] == "llm" and entry["name"] == "test-adapter"
    listing = client.get("/api/drama/adapters").json()
    assert any(a["name"] == "test-adapter" for a in listing["adapters"])


def test_cancel_task_endpoint_semantics(client):
    created = client.post("/api/drama/projects", json={"title": "取消例", "episodes": 1}).json()
    pid = created["project"]["id"]
    continued = client.post(f"/api/drama/projects/{pid}/continue", json={}).json()
    task_id = continued["task"]["id"]

    # 终态任务取消 → 409；不存在任务 → 404。
    terminal = client.post(f"/api/drama/tasks/{task_id}/cancel")
    assert terminal.status_code == 409
    missing = client.post("/api/drama/tasks/tsk_000000000000/cancel")
    assert missing.status_code == 404


def test_project_full_lifecycle(client):
    created = client.post(
        "/api/drama/projects",
        json={"title": "漫剧项目", "premise": "一个逆袭故事", "episodes": 1},
    ).json()
    pid = created["project"]["id"]

    detail = client.get(f"/api/drama/projects/{pid}").json()
    assert detail["project"]["id"] == pid
    assert detail["progress"]["project_id"] == pid
    assert detail["capabilities"]

    continued = client.post(f"/api/drama/projects/{pid}/continue", json={}).json()
    assert continued["task"]["project_id"] == pid
    assert continued["task"]["status"] in {"queued", "running", "succeeded", "partial", "failed"}

    progress = client.get(f"/api/drama/projects/{pid}/progress").json()
    assert progress["project_id"] == pid
    checklist = client.get(f"/api/drama/projects/{pid}/checklist").json()
    assert checklist["project_id"] == pid
    logs = client.get(f"/api/drama/projects/{pid}/logs?limit=20").json()
    assert "logs" in logs
    tasks = client.get(f"/api/drama/projects/{pid}/tasks").json()
    assert "tasks" in tasks

    project = client.get(f"/api/drama/projects/{pid}").json()["project"]
    _episodes, shots, characters = _project_structure(project)
    assert shots and characters

    approved = client.post(
        f"/api/drama/projects/{pid}/characters/{characters[0]}/approve", json={"approved": True}
    ).json()
    assert approved["character"]["status"] == "approved"

    updated = client.patch(f"/api/drama/projects/{pid}/shots/{shots[0]}", json={"title": "修订镜头"}).json()
    assert updated["shot"]["title"] == "修订镜头"

    run = client.post(f"/api/drama/projects/{pid}/shots/{shots[0]}/run", json={"stages": ["whitebox"]}).json()
    assert run["task"]["project_id"] == pid

    rerun = client.post(f"/api/drama/projects/{pid}/rerun-failed", json={}).json()
    assert rerun["task"]["project_id"] == pid

    regenerated = client.post(f"/api/drama/projects/{pid}/prompts/regenerate", json={"shot_id": shots[0]}).json()
    assert regenerated["updated"] >= 1

    asset = client.post(f"/api/drama/projects/{pid}/assets", json={"kind": "scene", "name": "场景 A"}).json()["asset"]
    aid = asset["id"]
    approved_asset = client.post(f"/api/drama/projects/{pid}/assets/{aid}/approve", json={}).json()["asset"]
    assert approved_asset["status"] == "approved"
    assert client.delete(f"/api/drama/projects/{pid}/assets/{aid}").json()["removed"] is True

    packs = client.get("/api/drama/templates", params={"kind": "style_packs"}).json()["items"]
    styled = client.post(f"/api/drama/projects/{pid}/style", json={"style_pack": packs[0]["id"]}).json()
    assert "project" in styled

    storyboard = client.post(
        f"/api/drama/projects/{pid}/storyboard", json={"genre": "urban-reversal", "episodes": 1}
    ).json()
    assert storyboard["project"]["id"] == pid

    episode = client.post(f"/api/drama/projects/{pid}/episodes", json={"title": "新集"}).json()["episode"]
    eid = episode["id"]
    scene = client.post(f"/api/drama/projects/{pid}/episodes/{eid}/scenes", json={"title": "新场"}).json()["scene"]
    scid = scene["id"]
    new_shot = client.post(f"/api/drama/projects/{pid}/scenes/{scid}/shots", json={"title": "新镜头"}).json()["shot"]
    nid = new_shot["id"]
    patched_ep = client.patch(f"/api/drama/projects/{pid}/episodes/{eid}", json={"title": "改集"}).json()["episode"]
    assert patched_ep["title"] == "改集"
    patched_sc = client.patch(f"/api/drama/projects/{pid}/scenes/{scid}", json={"title": "改场"}).json()["scene"]
    assert patched_sc["title"] == "改场"
    assert client.delete(f"/api/drama/projects/{pid}/shots/{nid}").json()["removed"] is True
    assert client.delete(f"/api/drama/projects/{pid}/episodes/{eid}").json()["removed"] is True

    exported = client.get(f"/api/drama/projects/{pid}/export").json()
    assert exported["schema"]

    imported = client.post("/api/drama/projects/import", json={"data": exported, "overwrite": False}).json()
    new_pid = imported["project"]["id"]
    assert new_pid != pid

    all_tasks = client.get("/api/drama/tasks").json()["tasks"]
    assert all_tasks
    task_detail = client.get(f"/api/drama/tasks/{all_tasks[0]['id']}").json()
    assert "logs" in task_detail
    task_logs = client.get(f"/api/drama/tasks/{all_tasks[0]['id']}/logs").json()
    assert "logs" in task_logs

    token_a = client.get(f"/api/drama/projects/{pid}/delete-preview").json()["confirm_token"]
    assert client.delete(f"/api/drama/projects/{pid}", params={"confirm_token": token_a}).json()["removed"] is True
    token_b = client.get(f"/api/drama/projects/{new_pid}/delete-preview").json()["confirm_token"]
    assert client.delete(f"/api/drama/projects/{new_pid}", params={"confirm_token": token_b}).json()["removed"] is True


def test_error_mapping(client):
    unknown = client.get("/api/drama/projects/prj_0000000000")
    assert unknown.status_code == 404
    body = unknown.json()
    assert body["detail"]
    assert body["error"]["code"] == "drama_not_found"

    pid = client.post("/api/drama/projects", json={"title": "e"}).json()["project"]["id"]

    bad_stage = client.post(f"/api/drama/projects/{pid}/continue", json={"stages": ["bogus"]})
    assert bad_stage.status_code == 400
    assert bad_stage.json()["error"]["code"] == "drama_validation_error"

    empty_patch = client.patch(f"/api/drama/projects/{pid}", json={})
    assert empty_patch.status_code == 400
    assert empty_patch.json()["error"]["code"] == "drama_validation_error"

    unknown_shot = client.post(f"/api/drama/projects/{pid}/shots/sht_0000000000/run", json={})
    assert unknown_shot.status_code == 404
    assert unknown_shot.json()["error"]["code"] == "drama_not_found"

    bad_kind = client.get("/api/drama/templates/no-such-kind/xyz")
    assert bad_kind.status_code in {400, 404}
    assert bad_kind.json()["error"]["code"] in {"drama_validation_error", "drama_not_found"}


def test_409_state_handler_registered(container):
    app = create_app(container)
    assert DramaStateError in app.exception_handlers


def test_legacy_routes_intact(client):
    assert client.get("/api/meta").status_code == 200
    paths = client.app.openapi()["paths"]
    assert "/api/drama/projects" in paths


# --------------------------------------------------------------------- MCP
def test_mcp_tool_list_contains_drama_tools(container):
    res = container.mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {tool["name"] for tool in res["result"]["tools"]}
    assert names >= READ_DRAMA_TOOLS
    assert names >= WRITE_DRAMA_TOOLS


def test_mcp_read_tool_call(container):
    res = container.mcp.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_drama_projects", "arguments": {}}}
    )
    assert res["result"]["isError"] is False
    payload = json.loads(res["result"]["content"][0]["text"])
    assert "projects" in payload


def test_mcp_write_tool_gating(container):
    container.settings.update({"features": {"mcp_write_access": False}})
    blocked = container.mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "create_drama_project", "arguments": {"project": {"title": "门控项目"}}},
        }
    )
    assert blocked["result"]["isError"] is True
    assert "写操作已被禁用" in blocked["result"]["content"][0]["text"]

    container.settings.update({"features": {"mcp_write_access": True}})
    ok = container.mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "create_drama_project", "arguments": {"project": {"title": "MCP 项目"}}},
        }
    )
    assert ok["result"]["isError"] is False
    payload = json.loads(ok["result"]["content"][0]["text"])
    assert payload["project"]["id"]


def test_mcp_argument_validation(container):
    missing = container.mcp.handle_message(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_drama_project", "arguments": {}}}
    )
    assert missing["result"]["isError"] is True
    assert "缺少必填参数" in missing["result"]["content"][0]["text"]

    extra = container.mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "list_drama_projects", "arguments": {"bogus": 1}},
        }
    )
    assert extra["result"]["isError"] is True
    assert "参数不支持" in extra["result"]["content"][0]["text"]


# --------------------------------------------------------------------- CLI
def _cli(args: list[str], data_dir: str) -> int:
    return cli_main(["drama", *args, "--data-dir", data_dir])


def _json_out(capsys) -> dict:
    text = capsys.readouterr().out
    return json.loads(text[text.index("{") :])


def test_cli_project_flow(tmp_path, capsys):
    data = str(tmp_path / "cli-data")

    assert _cli(["create", "--title", "CLI 漫剧", "--premise", "测试设定"], data) == 0
    capsys.readouterr()  # drain the human-readable create message

    assert _cli(["list", "--json"], data) == 0
    listed = _json_out(capsys)
    assert len(listed["projects"]) >= 1
    pid = listed["projects"][0]["id"]

    assert _cli(["show", pid, "--json"], data) == 0
    show = _json_out(capsys)
    assert show["project"]["id"] == pid

    assert _cli(["continue", pid, "--json"], data) == 0
    capsys.readouterr()
    assert _cli(["checklist", pid, "--json"], data) == 0
    capsys.readouterr()

    tpl_file = tmp_path / "templates.json"
    assert _cli(["templates-export", "--output", str(tpl_file)], data) == 0
    assert tpl_file.is_file()
    tpl = json.loads(tpl_file.read_text(encoding="utf-8"))
    assert "kinds" in tpl

    proj_file = tmp_path / "project.json"
    assert _cli(["export", pid, "--output", str(proj_file)], data) == 0
    assert proj_file.is_file()
    capsys.readouterr()

    assert _cli(["import", str(proj_file), "--json"], data) == 0
    imported = _json_out(capsys)
    assert imported["project"]["id"] != pid

    assert _cli(["capabilities", "--json"], data) == 0
    caps = _json_out(capsys)
    assert "llm" in caps


def test_cli_error_returns_nonzero(tmp_path):
    rc = cli_main(["drama", "show", "prj_0000000000", "--data-dir", str(tmp_path / "bad")])
    assert rc != 0


# ------------------------------------- 创建宽容性 / 项目与剧集编辑（v0.11.2）
def test_service_create_tolerates_blank_title_and_missing_episodes(container):
    service = container.drama

    default = service.create_project({})
    assert default["title"] == "未命名漫剧"
    assert len(default["episodes"]) == 1
    assert default["episodes"][0]["index"] == 1
    assert default["editable"] is True and "随时" in default["edit_hint"]
    # 提示字段不落盘，重新读取的项目文档保持干净
    stored = service.get_project(default["id"])
    assert "editable" not in stored and "edit_hint" not in stored
    summary = next(p for p in service.list_projects() if p["id"] == default["id"])
    assert summary["editable"] is True and summary["edit_hint"]
    assert summary["can_add_episode"] is True and summary["can_remove_episode"] is False

    blanks = [
        service.create_project({"title": "   "}),
        service.create_project({"title": "", "episodes": 0}),
        service.create_project({"title": "", "episodes": -4}),
        service.create_project({"title": "", "episodes": ""}),
        service.create_project({"title": "", "episodes": "abc"}),
        service.create_project({"title": "", "episodes": True}),
    ]
    for project in blanks:
        assert project["title"] == "未命名漫剧"
        assert len(project["episodes"]) == 1

    assert len(service.create_project({"episodes": "2"})["episodes"]) == 2
    assert len(service.create_project({"episodes": 99})["episodes"]) == 12
    # 项目模板自带标题时，空标题保留模板名
    tpl = service.create_project({"template_id": "tpl-urban-reversal-quick"})
    assert tpl["title"] and tpl["title"] != "未命名漫剧"


def test_rest_create_resilient_and_project_edit(client):
    created = client.post("/api/drama/projects", json={}).json()["project"]
    assert created["title"] == "未命名漫剧"
    assert len(created["episodes"]) == 1
    assert created["editable"] is True

    # 完全不带请求体也能创建
    no_body = client.post("/api/drama/projects").json()["project"]
    assert no_body["title"] == "未命名漫剧" and len(no_body["episodes"]) == 1

    zero = client.post("/api/drama/projects", json={"title": "  ", "episodes": 0}).json()["project"]
    assert zero["title"] == "未命名漫剧" and len(zero["episodes"]) == 1
    negative = client.post("/api/drama/projects", json={"episodes": -2}).json()["project"]
    assert len(negative["episodes"]) == 1
    legacy = client.post("/api/drama/projects", json={"title": "旧参数", "episodes": 2}).json()["project"]
    assert len(legacy["episodes"]) == 2 and legacy["title"] == "旧参数"

    pid = created["id"]
    patched = client.patch(
        f"/api/drama/projects/{pid}",
        json={"title": "改名后的漫剧", "genre": "suspense-reversal", "premise": "新的核心梗概", "notes": "制作备注"},
    )
    assert patched.status_code == 200
    project = patched.json()["project"]
    assert project["title"] == "改名后的漫剧"
    assert project["genre"] == "suspense-reversal"
    assert project["template_id"] == "genre:suspense-reversal"
    assert project["logline"] == "新的核心梗概" and project["synopsis"] == "新的核心梗概"
    assert project["notes"] == "制作备注"
    assert project["editable"] is True

    # 标题清空 → 回落稳定默认名；题材清空 → 回落默认题材
    cleared = client.patch(f"/api/drama/projects/{pid}", json={"title": "   ", "genre": ""}).json()["project"]
    assert cleared["title"] == "未命名漫剧"
    assert cleared["genre"] == "urban-reversal"

    detail = client.get(f"/api/drama/projects/{pid}").json()["project"]
    assert detail["title"] == "未命名漫剧" and detail["notes"] == "制作备注"


def test_rest_episode_add_rename_delete_and_last_episode_guard(client, container):
    project = client.post("/api/drama/projects", json={"title": "多集项目", "genre": "urban-reversal"}).json()[
        "project"
    ]
    pid = project["id"]
    first = project["episodes"][0]

    # 单集时删除被 409 拒绝，并给出明确提示
    blocked = client.delete(f"/api/drama/projects/{pid}/episodes/{first['id']}")
    assert blocked.status_code == 409
    body = blocked.json()
    assert body["error"]["code"] == "drama_state_error"
    assert "至少保留 1 集" in body["detail"]
    assert len(client.get(f"/api/drama/projects/{pid}").json()["project"]["episodes"]) == 1

    # 新增一集：默认按题材模板生成场景与镜头（不是空壳）
    added = client.post(f"/api/drama/projects/{pid}/episodes", json={"title": "复仇篇"})
    assert added.status_code == 200
    ep2 = added.json()["episode"]
    assert ep2["index"] == 2 and ep2["title"] == "复仇篇"
    assert ep2["generation"]["source"] == "genre"
    assert ep2["generation"]["shots"] > 0
    assert ep2["scenes"] and all(scene["shots"] for scene in ep2["scenes"])

    # 复用上一集分镜：新副本，镜头 id 全新
    ep3 = client.post(f"/api/drama/projects/{pid}/episodes", json={"title": "副本集", "scenes_source": "copy"}).json()[
        "episode"
    ]
    assert ep3["generation"]["source"] == "copy"
    assert ep3["generation"]["shots"] == ep2["generation"]["shots"]
    ids2 = {shot["id"] for scene in ep2["scenes"] for shot in scene["shots"]}
    ids3 = {shot["id"] for scene in ep3["scenes"] for shot in scene["shots"]}
    assert ids2 and ids2.isdisjoint(ids3)

    # 空集可选（明确要求时），否则不会出现空壳
    ep4 = client.post(f"/api/drama/projects/{pid}/episodes", json={"title": "空集", "scenes_source": "empty"}).json()[
        "episode"
    ]
    assert ep4["generation"] == {"source": "empty", "scenes": 0, "shots": 0}
    assert ep4["scenes"] == []

    # 重命名 / 概要；标题留空回落到「第 N 集」
    renamed = client.patch(
        f"/api/drama/projects/{pid}/episodes/{ep3['id']}", json={"title": "新名字", "summary": "本集概要"}
    ).json()["episode"]
    assert renamed["title"] == "新名字" and renamed["summary"] == "本集概要"
    reblank = client.patch(f"/api/drama/projects/{pid}/episodes/{ep4['id']}", json={"title": "  "}).json()["episode"]
    assert reblank["title"] == "第 4 集"

    # 新增的剧集可直接继续制作（走完八阶段占位/真实流水线）
    task = client.post(f"/api/drama/projects/{pid}/continue", json={}).json()["task"]
    assert task["status"] in {"succeeded", "partial"}
    fresh = client.get(f"/api/drama/projects/{pid}").json()["project"]
    fresh_ep2 = next(ep for ep in fresh["episodes"] if ep["id"] == ep2["id"])
    fresh_shots = [shot for scene in fresh_ep2["scenes"] for shot in scene["shots"]]
    assert fresh_shots and all(shot["status"] in {"preview", "ready"} for shot in fresh_shots)

    # 删除后重新编号；仍至少保留 1 集
    assert client.delete(f"/api/drama/projects/{pid}/episodes/{ep4['id']}").json()["removed"] is True
    assert client.delete(f"/api/drama/projects/{pid}/episodes/{ep3['id']}").json()["removed"] is True
    remaining = client.get(f"/api/drama/projects/{pid}").json()["project"]["episodes"]
    assert [ep["index"] for ep in remaining] == [1, 2]
    assert client.delete(f"/api/drama/projects/{pid}/episodes/{remaining[1]['id']}").json()["removed"] is True
    assert client.delete(f"/api/drama/projects/{pid}/episodes/{remaining[0]['id']}").status_code == 409


def test_old_project_pack_without_title_or_episodes_imports(client):
    old_pack = {"schema": "local-ai-hub.drama.project", "schema_version": 1, "title": "", "episodes": []}
    imported = client.post("/api/drama/projects/import", json={"data": old_pack}).json()["project"]
    assert imported["title"] == "未命名漫剧"
    assert len(imported["episodes"]) == 1
    assert imported["episodes"][0]["scenes"] == []
    assert imported["editable"] is True

    # 更早的旧包：缺少 title / episodes / schema 字段也能导入并补上一集
    legacy = client.post("/api/drama/projects/import", json={"project": {"genre": "urban-reversal"}}).json()["project"]
    assert legacy["title"] == "未命名漫剧"
    assert len(legacy["episodes"]) == 1


def test_cli_create_without_title_and_legacy_episodes(tmp_path, capsys):
    data = str(tmp_path / "cli-compat")

    assert _cli(["create", "--json"], data) == 0
    bare = _json_out(capsys)["project"]
    assert bare["title"] == "未命名漫剧"
    assert len(bare["episodes"]) == 1
    assert bare["editable"] is True and bare["edit_hint"]

    assert _cli(["create", "--title", "零集兼容", "--episodes", "0", "--json"], data) == 0
    zero = _json_out(capsys)["project"]
    assert zero["title"] == "零集兼容" and len(zero["episodes"]) == 1

    assert _cli(["create", "--episodes", "-3", "--json"], data) == 0
    negative = _json_out(capsys)["project"]
    assert negative["title"] == "未命名漫剧" and len(negative["episodes"]) == 1

    assert _cli(["create", "--title", "  ", "--episodes", "2", "--json"], data) == 0
    two = _json_out(capsys)["project"]
    assert two["title"] == "未命名漫剧" and len(two["episodes"]) == 2

    # 非 JSON 的人文提示含「可随时修改」引导
    assert _cli(["create"], data) == 0
    out = capsys.readouterr().out
    assert "未命名漫剧" in out and "随时修改" in out


def test_mcp_create_tolerates_missing_title_and_zero_episodes(container):
    container.settings.update({"features": {"mcp_write_access": True}})
    res = container.mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "create_drama_project", "arguments": {"project": {"title": "  ", "episodes": 0}}},
        }
    )
    assert res["result"]["isError"] is False
    project = json.loads(res["result"]["content"][0]["text"])["project"]
    assert project["title"] == "未命名漫剧"
    assert len(project["episodes"]) == 1
    assert project["editable"] is True


# ---------------------------------------- v0.11.3：先建后选 / 题材与分镜 / 自定义题材
def test_service_blank_project_then_apply_genre_and_switch(container):
    from local_ai_hub.drama import models as drama_models
    from local_ai_hub.drama.models import DramaNotFound, DramaValidationError

    service = container.drama
    blank = service.create_project({})
    pid = blank["id"]
    assert blank["title"] == "未命名漫剧" and blank["genre"] == ""
    assert blank["needs_genre"] is True and blank["setup_hint"] == drama_models.NEEDS_GENRE_HINT
    assert blank["editable"] is True
    assert len(blank["episodes"]) == 1 and blank["episodes"][0]["scenes"] == []
    assert blank["characters"] == [] and blank["assets"] == []
    stored = service.get_project(pid)
    assert stored["genre"] == "" and stored["episodes"][0]["scenes"] == []
    assert "needs_genre" not in stored and "setup_hint" not in stored
    summary = next(p for p in service.list_projects() if p["id"] == pid)
    assert summary["needs_genre"] is True and summary["has_genre"] is False and summary["shots"] == 0
    assert summary["genre_name"] == "" and summary["genre_source"] == "missing"
    # 空 genre 的 update 不会把空白项目偷偷改成默认题材
    assert service.update_project(pid, {"genre": ""})["genre"] == ""

    # 只填标题 / 只填集数也建空白项目（不落默认题材）
    titled = service.create_project({"title": "只填标题"})
    assert titled["title"] == "只填标题" and titled["genre"] == "" and titled["needs_genre"] is True
    two = service.create_project({"episodes": 2, "blank": True})
    assert two["genre"] == "" and len(two["episodes"]) == 2
    assert all(ep["scenes"] == [] for ep in two["episodes"])
    assert service.create_project({"mode": "blank"})["genre"] == ""

    # 详情内选题材：fill 对空白项目来说就是补全空剧集
    fill = service.apply_genre(pid, {"genre": "rebirth-revenge", "premise": "重回被陷害的那一天", "mode": "fill"})
    project, report = fill["project"], fill["applied"]
    assert project["genre"] == "rebirth-revenge" and project["needs_genre"] is False
    assert project["template_id"] == "genre:rebirth-revenge"
    assert project["style"]["style_pack"] == "suspense-noir" and report["style_pack"] == "suspense-noir"
    assert project["logline"] == "重回被陷害的那一天" and project["title"] == "未命名漫剧"
    assert report["mode"] == "fill" and report["replaced_existing"] is False
    assert report["filled_episodes"] == 1 and report["episodes_touched"] == 1
    assert report["shots"] == report["shots_generated"] == 6 and report["scenes"] == 2
    assert report["characters_added"] and report["assets_added"]
    assert report["characters_kept"] == 0 and report["assets_kept"] == 0
    assert project["pipeline"]["script"]["status"] == "done" and project["pipeline"]["script"]["simulated"] is False
    for ep in project["episodes"]:
        for scene in ep["scenes"]:
            for shot in scene["shots"]:
                assert shot["image_prompt"] and shot["video_prompt"] and shot["whitebox"]["prompt"]

    # 第二集（空白）用 fill 只补空剧集；第三集带分镜不受影响
    add_two = service.create_project({"title": "多集漫剧", "genre": "urban-reversal", "episodes": 2})
    assert len(add_two["episodes"]) > 1

    # 已有分镜：切换题材 replace 保留标题/备注/已有角色 id+定稿/原创角色、已有资产、剧集 id
    service.update_project(pid, {"notes": "保留备注"})
    lead = next(c for c in service.get_project(pid)["characters"] if c["role"] == "lead")
    service.approve_character(pid, lead["id"], True)
    mine = service.upsert_character(pid, {"name": "我的原创角色", "role": "supporting", "description": "自己加的角色"})
    my_asset = service.upsert_asset(pid, {"name": "我的道具", "kind": "prop", "description": "自己加的资产"})
    ep_ids_before = [ep["id"] for ep in service.get_project(pid)["episodes"]]
    shots_before = sum(len(scene["shots"]) for ep in service.get_project(pid)["episodes"] for scene in ep["scenes"])
    assert shots_before == 6

    switched = service.apply_genre(pid, {"genre": "war-god-returns", "style_pack": "anime-cell"})
    project2, report2 = switched["project"], switched["applied"]
    assert project2["genre"] == "war-god-returns" and report2["genre_name"] == "战神归来"
    assert report2["mode"] == "replace" and report2["replaced_existing"] is True
    assert report2["style_pack"] == "anime-cell" and project2["style"]["style_pack"] == "anime-cell"
    assert project2["title"] == "未命名漫剧" and project2["notes"] == "保留备注"
    assert project2["logline"] == "重回被陷害的那一天"  # 不传 premise 保留已有梗概
    assert [ep["id"] for ep in project2["episodes"]] == ep_ids_before
    chars2 = service.get_project(pid)["characters"]
    kept_lead = next(c for c in chars2 if c["id"] == lead["id"])
    assert kept_lead["name"] == lead["name"] and kept_lead["status"] == "approved"
    assert any(c["id"] == mine["id"] and c["name"] == "我的原创角色" for c in chars2)
    assets2 = service.get_project(pid)["assets"]
    assert any(a["id"] == my_asset["id"] and a["name"] == "我的道具" for a in assets2)
    assert report2["characters_kept"] == 4 and report2["assets_kept"] == 4
    assert report2["characters_added"] and report2["assets_added"]
    assert report2["shots"] == report2["shots_generated"] > 0
    assert all(shot["image_prompt"] for ep in project2["episodes"] for sc in ep["scenes"] for shot in sc["shots"])

    # 切换题材不指定风格包 → 采用新题材默认风格包；已有分镜 fill 不再重写任何镜头
    shot_ids = [s["id"] for ep in service.get_project(pid)["episodes"] for sc in ep["scenes"] for s in sc["shots"]]
    filled = service.apply_genre(pid, {"genre": "rule-horror", "mode": "fill", "premise": "新梗概"})
    p3, r3 = filled["project"], filled["applied"]
    assert p3["genre"] == "rule-horror" and r3["style_pack"] == "folklore-night"
    assert r3["scenes_generated"] == 0 and r3["shots_generated"] == 0 and r3["filled_episodes"] == 0
    assert r3["replaced_existing"] is False
    assert [
        s["id"] for ep in service.get_project(pid)["episodes"] for sc in ep["scenes"] for s in sc["shots"]
    ] == shot_ids
    assert p3["logline"] == "新梗概"
    assert "保持不变" in r3["note"]
    # replace 别名与多集编号前缀
    multi = service.apply_genre(add_two["id"], {"genre": "cyberpunk", "mode": "regenerate"})
    assert multi["applied"]["mode"] == "replace" and multi["applied"]["episodes"] == 2
    assert multi["applied"]["scenes_generated"] == multi["applied"]["scenes"]
    multi_scenes = [sc["title"] for ep in multi["project"]["episodes"] for sc in ep["scenes"]]
    assert any("（第 1 集）" in title for title in multi_scenes)
    assert any("（第 2 集）" in title for title in multi_scenes)

    # 未知题材 / 未知 mode / 空白且无题材
    with pytest.raises(DramaNotFound):
        service.apply_genre(pid, {"genre": "no-such-genre"})
    with pytest.raises(DramaValidationError):
        service.apply_genre(pid, {"genre": "cyberpunk", "mode": "bogus"})
    with pytest.raises(DramaNotFound):
        service.apply_genre(pid, {"genre": "cyberpunk", "style_pack": "no-such-style"})
    fresh_blank = service.create_project({})
    with pytest.raises(DramaValidationError):
        service.apply_genre(fresh_blank["id"], {})
    with pytest.raises(DramaNotFound):
        service.apply_genre("prj_" + "0" * 10, {"genre": "cyberpunk"})


def test_service_custom_genre_crud_persists_across_instances(tmp_path):
    from local_ai_hub.drama import DramaService
    from local_ai_hub.drama.models import DramaNotFound, DramaStateError, DramaValidationError

    svc = DramaService(data_dir=tmp_path)
    listed = svc.list_genres()
    assert listed["count"] == len(listed["genres"]) >= 26
    assert listed["builtin_count"] == len(listed["builtin"]) >= 26
    assert listed["custom_count"] == 0 and listed["custom"] == []
    assert all(
        g["source"] == "builtin" and g["source_label"] == "内置" and g["editable"] is False for g in listed["builtin"]
    )
    assert {g["id"] for g in listed["builtin"]} >= {
        "urban-reversal",
        "rebirth-revenge",
        "cyberpunk",
        "paranormal-livestream",
    }

    # 从零创建 → 通用骨架
    created = svc.create_genre(
        {
            "name": "赛博修仙",
            "description": "霓虹都市修仙",
            "tags": "修仙，赛博",
            "premise": "炼气期黑客被雷劈进赛博天庭",
        }
    )
    gid = created["id"]
    assert created["source"] == "custom" and created["source_label"] == "自定义" and created["editable"] is True
    assert created["builtin"] is False and created["base_genre"] is None
    assert len(created["story"]["characters"]) >= 3 and len(created["story"]["assets"]) >= 3
    assert sum(len(sc["shots"]) for sc in created["story"]["scenes"]) >= 6
    # 基于内置题材复制骨架
    based = svc.create_genre({"name": "仙侠重生", "base_genre": "xuanhuan-cultivation", "style_pack": "guofeng-ink"})
    base_genre = svc.get_genre("xuanhuan-cultivation")
    assert based["base_genre"] == "xuanhuan-cultivation" and based["style_pack"] == "guofeng-ink"
    assert [c["name"] for c in based["story"]["characters"]] == [c["name"] for c in base_genre["story"]["characters"]]
    listed = svc.list_genres()
    assert listed["custom_count"] == 2 and listed["count"] == listed["builtin_count"] + 2
    assert {g["id"] for g in listed["custom"]} == {gid, based["id"]}
    assert {g["id"] for g in listed["builtin"]} == {g["id"] for g in listed["builtin"]}  # 内置列表不受影响

    # 新实例重载后自定义题材仍在
    reopened = DramaService(data_dir=tmp_path)
    assert reopened.get_genre(gid)["name"] == "赛博修仙" and reopened.get_genre(gid)["source"] == "custom"
    assert reopened.list_genres()["custom_count"] == 2

    # 编辑
    edited = reopened.update_genre(
        gid, {"name": "赛博修仙传", "description": "改过", "tags": ["修仙", "热血"], "premise": "新梗概"}
    )
    assert edited["name"] == "赛博修仙传" and edited["description"] == "改过" and edited["tags"] == ["修仙", "热血"]
    assert edited["story"]["logline"] == "新梗概"
    with pytest.raises(DramaStateError):
        reopened.update_genre("urban-reversal", {"name": "篡改"})
    with pytest.raises(DramaStateError):
        reopened.delete_genre("rebirth-revenge")
    with pytest.raises(DramaNotFound):
        reopened.update_genre("usr-gen-missing", {"name": "x"})
    with pytest.raises(DramaValidationError):
        reopened.create_genre({"name": "赛博修仙传"})
    with pytest.raises(DramaValidationError):
        reopened.create_genre({"name": ""})

    # 自定义题材可直接用来建项目（模板路径）并生成完整分镜
    built = reopened.create_project({"title": "自定义题材项目", "genre": gid})
    shots = [s for ep in built["episodes"] for sc in ep["scenes"] for s in sc["shots"]]
    assert built["genre"] == gid and shots and all(s["image_prompt"] for s in shots)

    # 另存为自定义：内置 → 自定义副本
    copied = reopened.save_genre_as_custom("urban-reversal")
    assert (
        copied["name"] == "都市逆袭（自定义）"
        and copied["source"] == "custom"
        and copied["base_genre"] == "urban-reversal"
    )
    assert reopened.list_genres()["custom_count"] == 3

    # 删除自定义 → 项目数据保留
    assert reopened.delete_genre(gid) is True
    with pytest.raises(DramaNotFound):
        reopened.get_genre(gid)
    kept = reopened.get_project(built["id"])
    assert kept["genre"] == gid and [s["id"] for ep in kept["episodes"] for sc in ep["scenes"] for s in sc["shots"]]
    # 已删除的题材不能再被应用；可重新选别的题材
    with pytest.raises(DramaNotFound):
        reopened.apply_genre(built["id"], {"genre": gid})
    recovered = reopened.apply_genre(built["id"], {"genre": "cute-kids"})["project"]
    assert recovered["genre"] == "cute-kids" and recovered["title"] == "自定义题材项目"
    assert DramaService(data_dir=tmp_path).list_genres()["custom_count"] == 2


def test_rest_genres_crud_save_as_apply_and_pack(client):
    listed = client.get("/api/drama/genres").json()
    assert listed["count"] == len(listed["genres"]) >= 26
    assert listed["builtin_count"] >= 26 and listed["custom_count"] == 0
    for genre in listed["genres"]:
        assert genre["source"] in {"builtin", "custom", "imported"}
        assert genre["source_label"] in {"内置", "自定义", "导入"}
        assert isinstance(genre["builtin"], bool) and isinstance(genre["editable"], bool)
    templates = client.get("/api/drama/templates").json()["templates"]["genres"]
    assert any(g["id"] == "paranormal-livestream" and g["source"] == "builtin" and "story" in g for g in templates)

    # 创建：从零 / 基于模板 / 缺 name / 重名 → 400
    created = client.post(
        "/api/drama/genres",
        json={"name": "赛博修仙", "description": "霓虹都市修仙", "tags": "修仙,赛博", "premise": "炼气期黑客被雷劈"},
    )
    assert created.status_code == 200
    gid_genre = created.json()["genre"]
    gid = gid_genre["id"]
    assert gid.startswith("usr-gen-") and gid_genre["source_label"] == "自定义" and gid_genre["builtin"] is False
    assert gid_genre["editable"] is True and gid_genre["story"]["characters"]
    assert sum(len(sc["shots"]) for sc in gid_genre["story"]["scenes"]) >= 6
    assert client.post("/api/drama/genres", json={"name": "赛博修仙"}).status_code == 400
    assert client.post("/api/drama/genres").status_code == 400
    assert client.post("/api/drama/genres", json={"name": "坏基础", "base_genre": "nope"}).status_code == 404

    base = client.get("/api/drama/genres/xuanhuan-cultivation").json()["genre"]
    based = client.post("/api/drama/genres", json={"name": "仙侠重生", "base_genre": "xuanhuan-cultivation"}).json()[
        "genre"
    ]
    assert based["base_genre"] == "xuanhuan-cultivation" and based["style_pack"] == base["style_pack"]
    assert [c["name"] for c in based["story"]["characters"]] == [c["name"] for c in base["story"]["characters"]]
    assert client.get("/api/drama/genres/no-such-genre").status_code == 404

    # 编辑自定义；内置不可改/删（409）
    patched = client.patch(
        f"/api/drama/genres/{gid}",
        json={"name": "赛博修仙传", "description": "改过", "tags": ["修仙", "热血"], "premise": "新梗概"},
    ).json()["genre"]
    assert (
        patched["name"] == "赛博修仙传"
        and patched["tags"] == ["修仙", "热血"]
        and patched["story"]["logline"] == "新梗概"
    )
    assert client.patch(f"/api/drama/genres/{gid}", json={"name": "仙侠重生"}).status_code == 400  # 重名
    assert client.patch(f"/api/drama/genres/{gid}", json={}).status_code == 400
    assert client.patch("/api/drama/genres/urban-reversal", json={"name": "篡改"}).status_code == 409
    assert client.delete("/api/drama/genres/urban-reversal").status_code == 409
    assert client.patch("/api/drama/genres/usr-gen-nope", json={"name": "x"}).status_code == 404

    # 另存为自定义
    copy = client.post("/api/drama/genres/urban-reversal/save-as", json={"name": "我的都市逆袭"}).json()["genre"]
    assert copy["name"] == "我的都市逆袭" and copy["source"] == "custom" and copy["base_genre"] == "urban-reversal"
    assert client.post("/api/drama/genres/no-such/save-as", json={}).status_code == 404

    # 空白项目（先建后选）→ 详情内应用自定义题材（fill）
    blank = client.post("/api/drama/projects", json={}).json()["project"]
    pid = blank["id"]
    assert blank["title"] == "未命名漫剧" and blank["genre"] == "" and blank["needs_genre"] is True
    assert blank["episodes"][0]["scenes"] == []
    assert client.post(f"/api/drama/projects/{pid}/apply-genre", json={}).status_code == 400  # 无题材可选
    applied = client.post(
        f"/api/drama/projects/{pid}/apply-genre",
        json={"genre": gid, "premise": "霓虹下的修仙者", "mode": "fill"},
    )
    assert applied.status_code == 200
    body = applied.json()
    assert body["project"]["genre"] == gid and body["project"]["needs_genre"] is False
    assert body["project"]["title"] == "未命名漫剧" and body["project"]["logline"] == "霓虹下的修仙者"
    assert body["applied"]["genre_source"] == "custom" and body["applied"]["filled_episodes"] == 1
    assert body["applied"]["shots"] > 0
    # 应用后：自定义题材徽标出现在 list_projects 摘要里
    summary = next(p for p in client.get("/api/drama/projects").json()["projects"] if p["id"] == pid)
    assert summary["genre_name"] == "赛博修仙传" and summary["genre_source"] == "custom"
    assert summary["needs_genre"] is False and summary["has_genre"] is True

    # 已有分镜：切换内置题材 replace，保留标题/备注/角色 id 与定稿
    client.patch(f"/api/drama/projects/{pid}", json={"title": "改过标题的漫剧", "notes": "保留备注"})
    lead = next(
        c for c in client.get(f"/api/drama/projects/{pid}").json()["project"]["characters"] if c["role"] == "lead"
    )
    client.post(f"/api/drama/projects/{pid}/characters/{lead['id']}/approve", json={"approved": True})
    switched = client.post(
        f"/api/drama/projects/{pid}/apply-genre", json={"genre": "war-god-returns", "style_pack": "anime-cell"}
    ).json()
    assert switched["applied"]["replaced_existing"] is True and switched["applied"]["style_pack"] == "anime-cell"
    fresh = client.get(f"/api/drama/projects/{pid}").json()["project"]
    assert fresh["title"] == "改过标题的漫剧" and fresh["notes"] == "保留备注" and fresh["genre"] == "war-god-returns"
    kept = next(c for c in fresh["characters"] if c["id"] == lead["id"])
    assert kept["name"] == lead["name"] and kept["status"] == "approved"
    assert fresh["logline"] == "霓虹下的修仙者"

    # 错误映射
    assert client.post(f"/api/drama/projects/{pid}/apply-genre", json={"genre": "no-such"}).status_code == 404
    assert (
        client.post(f"/api/drama/projects/{pid}/apply-genre", json={"genre": gid, "mode": "bogus"}).status_code == 400
    )
    assert (
        client.post(f"/api/drama/projects/{pid}/apply-genre", json={"genre": gid, "style_pack": "nope"}).status_code
        == 404
    )
    other_blank = client.post("/api/drama/projects", json={"title": "空项目"}).json()["project"]
    assert other_blank["genre"] == ""

    # 模板包导出/导入涵盖自定义题材；内置不可覆盖
    exported = client.post(
        "/api/drama/templates/export", json={"kinds": ["genres"], "ids": [copy["id"], "urban-reversal"]}
    ).json()
    assert {g["id"] for g in exported["kinds"]["genres"]} == {copy["id"], "urban-reversal"}
    assert client.post("/api/drama/templates/validate", json={"data": exported}).json()["valid"] is True
    imported = client.post("/api/drama/templates/import", json={"data": exported, "overwrite": True}).json()
    assert copy["id"] in imported["imported"]["genres"]
    assert any("urban-reversal" in item and "内置" in item for item in imported["skipped"])
    assert client.get("/api/drama/genres/urban-reversal").json()["genre"]["name"] == "都市逆袭"
    assert client.get(f"/api/drama/genres/{copy['id']}").json()["genre"]["source"] == "custom"

    # 删除自定义题材：项目数据保留；再次删除 404
    removed = client.delete(f"/api/drama/genres/{gid}").json()
    assert removed == {"removed": True, "genre_id": gid}
    assert client.get(f"/api/drama/genres/{gid}").status_code == 404
    assert client.delete(f"/api/drama/genres/{gid}").status_code == 404
    still = client.get(f"/api/drama/projects/{pid}").json()["project"]
    assert still["genre"] == "war-god-returns" and still["episodes"]
    assert client.get("/api/drama/genres").json()["custom_count"] == 2


def test_cli_genres_custom_crud_and_apply_genre(tmp_path, capsys):
    data = str(tmp_path / "cli-genres")

    # 无参创建 = 空白项目（先建后选）
    assert _cli(["create", "--json"], data) == 0
    blank = _json_out(capsys)["project"]
    assert blank["title"] == "未命名漫剧" and blank["genre"] == "" and blank["needs_genre"] is True
    pid = blank["id"]
    assert _cli(["create"], data) == 0
    out = capsys.readouterr().out
    assert "尚未选择题材" in out and "apply-genre" in out

    # 题材列表：全部 / 仅内置
    assert _cli(["genres", "--json"], data) == 0
    listed = _json_out(capsys)
    assert listed["count"] >= 26 and listed["builtin_count"] >= 26 and listed["custom_count"] == 0
    assert any(g["id"] == "rebirth-revenge" for g in listed["genres"])
    assert _cli(["genres", "--kind", "builtin", "--json"], data) == 0
    only = _json_out(capsys)
    assert only["count"] == only["builtin_count"] >= 26 and all(g["builtin"] for g in only["genres"])
    assert _cli(["genres"], data) == 0
    out = capsys.readouterr().out
    assert "都市逆袭" in out and "重生复仇" in out and "[内置]" in out and "genre-create" in out

    # 自定义题材：从零创建 / 基于模板创建
    assert (
        _cli(
            [
                "genre-create",
                "--name",
                "赛博修仙",
                "--description",
                "霓虹修仙",
                "--tags",
                "修仙,赛博",
                "--premise",
                "炼气期黑客被雷劈",
                "--json",
            ],
            data,
        )
        == 0
    )
    custom = _json_out(capsys)["genre"]
    gid = custom["id"]
    assert gid.startswith("usr-gen-") and custom["source"] == "custom" and custom["source_label"] == "自定义"
    assert custom["story"]["characters"] and custom["story"]["scenes"]
    assert _cli(["genre-create", "--name", "仙侠重生", "--base-genre", "xuanhuan-cultivation", "--json"], data) == 0
    based = _json_out(capsys)["genre"]
    assert based["base_genre"] == "xuanhuan-cultivation"
    assert len(based["story"]["characters"]) >= 3
    # 缺 --name / 重名 → 非 0
    assert _cli(["genre-create"], data) != 0
    assert _cli(["genre-create", "--name", "赛博修仙"], data) != 0

    assert _cli(["genres", "--kind", "custom", "--json"], data) == 0
    customs = _json_out(capsys)
    assert customs["count"] == customs["custom_count"] == 2
    assert _cli(["genres"], data) == 0
    out = capsys.readouterr().out
    assert "赛博修仙" in out and "[自定义]" in out

    # 编辑 / 内置不可改
    assert (
        _cli(
            ["genre-update", gid, "--name", "赛博修仙传", "--description", "改过", "--tags", "修仙,热血", "--json"],
            data,
        )
        == 0
    )
    updated = _json_out(capsys)["genre"]
    assert updated["name"] == "赛博修仙传" and updated["description"] == "改过" and updated["tags"] == ["修仙", "热血"]
    assert _cli(["genre-update", gid], data) != 0  # 没有字段
    assert _cli(["genre-update", "urban-reversal", "--name", "篡改"], data) != 0
    assert _cli(["genre-delete", "urban-reversal"], data) != 0

    # 应用题材（空白项目 fill）+ 切换（replace）
    assert _cli(["apply-genre", pid, "--genre", gid, "--premise", "CLI 梗概", "--mode", "fill", "--json"], data) == 0
    applied = _json_out(capsys)
    assert applied["project"]["genre"] == gid and applied["project"]["needs_genre"] is False
    assert applied["project"]["logline"] == "CLI 梗概" and applied["project"]["title"] == "未命名漫剧"
    assert applied["applied"]["mode"] == "fill" and applied["applied"]["shots"] > 0
    assert _cli(["apply-genre", pid, "--genre", "rebirth-revenge", "--json"], data) == 0
    switched = _json_out(capsys)
    assert switched["applied"]["mode"] == "replace" and switched["applied"]["replaced_existing"] is True
    assert switched["project"]["genre"] == "rebirth-revenge" and switched["project"]["title"] == "未命名漫剧"
    assert switched["project"]["logline"] == "CLI 梗概"
    assert _cli(["apply-genre", pid, "--genre", "rebirth-revenge", "--mode", "fill"], data) == 0
    out = capsys.readouterr().out
    assert "已应用题材" in out and "重生复仇" in out and "保持不变" in out
    assert _cli(["apply-genre", pid, "--genre", "no-such"], data) != 0
    # list 显示中文题材名
    assert _cli(["list", "--json"], data) == 0
    listed_projects = _json_out(capsys)["projects"]
    entry = next(p for p in listed_projects if p["id"] == pid)
    assert entry["genre_name"] == "重生复仇" and entry["genre_source"] == "builtin"
    assert entry["needs_genre"] is False

    # 另存为自定义 / 删除自定义
    assert _cli(["genre-save-as", "urban-reversal", "--json"], data) == 0
    copy = _json_out(capsys)["genre"]
    assert copy["name"] == "都市逆袭（自定义）" and copy["source"] == "custom"
    assert _cli(["genre-delete", gid, "--json"], data) == 0
    assert _json_out(capsys) == {"removed": True, "genre_id": gid}
    assert _cli(["genre-delete", gid], data) != 0
    assert _cli(["show", pid, "--json"], data) == 0
    still = _json_out(capsys)["project"]
    assert still["genre"] == "rebirth-revenge" and still["episodes"]


def test_mcp_genre_tools_read_write_and_gating(container):
    container.settings.update({"features": {"mcp_write_access": True}})

    def call(name, arguments, rid=1):
        res = container.mcp.handle_message(
            {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        payload = json.loads(res["result"]["content"][0]["text"]) if res["result"]["isError"] is False else None
        return res, payload

    # 工具清单：drama 共 26 个（11 读 + 15 写）
    listed = container.mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {tool["name"] for tool in listed}
    assert names >= READ_DRAMA_TOOLS | WRITE_DRAMA_TOOLS
    assert len(READ_DRAMA_TOOLS) == 11 and len(WRITE_DRAMA_TOOLS) == 15
    drama_names = {n for n in names if "drama" in n}
    assert len(drama_names) == 26

    # 读工具
    res, payload = call("list_drama_genres", {})
    assert res["result"]["isError"] is False
    assert payload["count"] >= 26 and payload["builtin_count"] >= 26
    res, payload = call("get_drama_genre", {"genre_id": "cyberpunk"})
    assert res["result"]["isError"] is False and payload["genre"]["name"] == "赛博朋克"
    res, _ = call("get_drama_genre", {"genre_id": "nope"})
    assert res["result"]["isError"] is True

    # 写工具：create_drama_project {} → 空白项目
    res, payload = call("create_drama_project", {"project": {}})
    assert res["result"]["isError"] is False
    blank = payload["project"]
    assert blank["title"] == "未命名漫剧" and blank["genre"] == "" and blank["needs_genre"] is True
    pid = blank["id"]

    # 自定义题材 CRUD
    res, payload = call(
        "create_drama_genre",
        {"name": "赛博修仙", "description": "霓虹修仙", "tags": ["修仙", "赛博"], "premise": "炼气期黑客被雷劈"},
    )
    assert res["result"]["isError"] is False
    gid = payload["genre"]["id"]
    assert payload["genre"]["source"] == "custom" and payload["genre"]["editable"] is True
    res, payload = call("create_drama_genre", {"name": "仙侠重生", "base_genre": "xuanhuan-cultivation"})
    assert res["result"]["isError"] is False and payload["genre"]["base_genre"] == "xuanhuan-cultivation"
    res, _ = call("create_drama_genre", {})
    assert res["result"]["isError"] is True and "缺少必填参数" in res["result"]["content"][0]["text"]
    res, _ = call("create_drama_genre", {"name": "赛博修仙"})
    assert res["result"]["isError"] is True
    res, payload = call("update_drama_genre", {"genre_id": gid, "name": "赛博修仙传", "tags": ["修仙", "热血"]})
    assert res["result"]["isError"] is False and payload["genre"]["name"] == "赛博修仙传"
    res, _ = call("update_drama_genre", {"genre_id": "urban-reversal", "name": "篡改"})
    assert res["result"]["isError"] is True
    res, _ = call("update_drama_genre", {"genre_id": gid})
    assert res["result"]["isError"] is True
    res, payload = call("save_drama_genre_as_custom", {"genre_id": "urban-reversal"})
    assert res["result"]["isError"] is False and payload["genre"]["name"] == "都市逆袭（自定义）"

    # 应用题材：fill / replace / 非法 mode
    res, payload = call("apply_drama_genre", {"project_id": pid, "genre": gid, "premise": "MCP 梗概", "mode": "fill"})
    assert res["result"]["isError"] is False
    assert payload["project"]["genre"] == gid and payload["project"]["needs_genre"] is False
    assert payload["project"]["logline"] == "MCP 梗概" and payload["applied"]["shots"] > 0
    res, payload = call("apply_drama_genre", {"project_id": pid, "genre": "war-god-returns"})
    assert res["result"]["isError"] is False
    assert payload["applied"]["mode"] == "replace" and payload["applied"]["replaced_existing"] is True
    assert payload["project"]["title"] == "未命名漫剧" and payload["project"]["logline"] == "MCP 梗概"
    res, _ = call("apply_drama_genre", {"project_id": pid, "genre": gid, "mode": "bogus"})
    assert res["result"]["isError"] is True
    res, _ = call("apply_drama_genre", {"project_id": pid, "genre": "no-such"})
    assert res["result"]["isError"] is True
    res, _ = call("apply_drama_genre", {"project_id": pid})
    assert res["result"]["isError"] is True

    # 删除自定义；内置不可删
    res, payload = call("delete_drama_genre", {"genre_id": gid})
    assert res["result"]["isError"] is False and payload == {"removed": True, "genre_id": gid}
    res, _ = call("delete_drama_genre", {"genre_id": "rebirth-revenge"})
    assert res["result"]["isError"] is True
    res, _ = call("get_drama_genre", {"genre_id": gid})
    assert res["result"]["isError"] is True

    # 写门控：关闭后所有新写工具被拦
    container.settings.update({"features": {"mcp_write_access": False}})
    for tool_name, arguments in (
        ("apply_drama_genre", {"project_id": pid, "genre": "cyberpunk"}),
        ("create_drama_genre", {"name": "被拦题材"}),
        ("update_drama_genre", {"genre_id": "usr-gen-x", "name": "x"}),
        ("delete_drama_genre", {"genre_id": "usr-gen-x"}),
        ("save_drama_genre_as_custom", {"genre_id": "urban-reversal"}),
    ):
        res, _ = call(tool_name, arguments)
        assert res["result"]["isError"] is True and "写操作已被禁用" in res["result"]["content"][0]["text"], tool_name
    # 读工具不受门控影响
    res, payload = call("list_drama_genres", {})
    assert res["result"]["isError"] is False
