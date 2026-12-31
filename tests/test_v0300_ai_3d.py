"""Regression tests for the v0.30.0 professional-mode「AI 3D 建模」backend.

All tests are offline: the LLM is injected as a fake callable, and subprocess
execution is controlled by fake processes unless a real headless Blender is
available (then one minimal cube integration test runs against it). Tests must
not touch the running Blender GUI / MCP session and must not access the network.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.lifecycle.services.ai_3d import (
    Ai3dCancelled,
    Ai3dError,
    Ai3dService,
)

# --------------------------------------------------------------------------- fakes
VALID_CUBE_SCRIPT = """
import bpy
import mathutils

bpy.ops.mesh.primitive_cube_add(size=1.5, location=(0.0, 0.0, 0.0))
obj = bpy.context.active_object
obj.name = "TestCube"
"""


class FakeWorkbench:
    def __init__(self, models: list[dict[str, Any]]) -> None:
        self.models = models

    def list_models(self) -> list[dict[str, Any]]:
        return list(self.models)


def _local_chat_model() -> dict[str, Any]:
    return {
        "uid": "chat-local-1",
        "name": "Local Chat",
        "workbench_type": "chat",
        "supported": True,
        "runtime": "ollama",
        "endpoint": "http://127.0.0.1:11434",
        "runtime_model": "local-chat:latest",
    }


def _make_service(tmp_paths: Any, models: list[dict[str, Any]] | None = None) -> Ai3dService:
    workbench = FakeWorkbench(models if models is not None else [_local_chat_model()])
    container = SimpleNamespace(paths=tmp_paths, workbench=workbench)
    return Ai3dService(container)


def _fake_llm_returning(script: str):
    def _invoke(_ref: str, _messages: list[dict[str, str]], _timeout: float) -> str:
        return script

    return _invoke


@pytest.fixture()
def service(tmp_paths: Any) -> Ai3dService:
    return _make_service(tmp_paths)


def _execute_approved(service: Ai3dService, project_id: str, plan_id: str, **kwargs: Any) -> dict[str, Any]:
    approval = service.approve(project_id, plan_id)
    return service.execute(project_id, plan_id, approved=True, approval_token=approval["approval_token"], **kwargs)


def _fake_blender_ok(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    monkeypatch.setattr(
        service,
        "detect_blender",
        lambda: {
            "available": True,
            "path": "C:\\fake\\blender.exe",
            "version": "5.3.0",
            "source": "test",
            "error": None,
        },
    )


# ------------------------------------------------------------- blender detect
def test_detect_blender_no_candidates(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    monkeypatch.setattr(service, "_blender_candidates", lambda: [])
    result = service.detect_blender()
    assert result["available"] is False
    assert result["path"] is None
    assert result["error"]


def test_status_lists_local_model(service: Ai3dService) -> None:
    status = service.status()
    refs = [m["ref"] for m in status["models"]]
    assert "local:chat-local-1" in refs
    local = next(m for m in status["models"] if m["ref"] == "local:chat-local-1")
    assert local["kind"] == "local"
    # 状态中不得出现任何密钥字段
    assert "api_key" not in status["config"]


def test_endpoint_merged_without_secret(tmp_paths: Any) -> None:
    service = _make_service(tmp_paths, models=[])
    service._endpoints.add_endpoint(
        {
            "name": "远程兼容端点",
            "base_url": "http://127.0.0.1:8080/v1",
            "protocol": "openai",
            "model": "qwen3:8b",
            "api_key": "sk-secret-xyz",
            "enabled": True,
        }
    )
    refs = [m["ref"] for m in service._available_models()]
    assert any(ref.startswith("endpoint:") for ref in refs)
    status = json.dumps(service.status(), ensure_ascii=False)
    assert "sk-secret-xyz" not in status


# --------------------------------------------------------------------- planning
def test_plan_blender_missing(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    monkeypatch.setattr(
        service,
        "detect_blender",
        lambda: {"available": False, "path": None, "version": None, "source": None, "error": "未检测到"},
    )
    with pytest.raises(Ai3dError, match="Blender"):
        service.plan("做一个立方体")


def test_plan_no_models(tmp_paths: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _make_service(tmp_paths, models=[])
    monkeypatch.setattr(
        service,
        "detect_blender",
        lambda: {"available": True, "path": "C:/fake/blender.exe", "version": "5.3", "source": "test", "error": None},
    )
    with pytest.raises(Ai3dError, match="对话模型"):
        service.plan("做一个立方体")


def test_plan_with_fake_llm(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning("```python\n" + VALID_CUBE_SCRIPT + "\n```"))
    result = service.plan("一个测试立方体")
    assert result["plan_id"]
    assert result["project_id"]
    assert "primitive_cube_add" in result["script"]

    project = service.get_project(result["project_id"])
    assert project["pending_plan"]["plan_id"] == result["plan_id"]
    assert project["status"] == "pending"
    # 脚本已落盘到项目目录
    assert (Path(project["dir"]) / "generated_script.py").exists()


def test_plan_iterates_previous(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    captured: dict[str, Any] = {}

    def _invoke(ref: str, messages: list[dict[str, str]], timeout: float) -> str:
        captured["messages"] = messages
        return VALID_CUBE_SCRIPT

    monkeypatch.setattr(service, "_invoke_llm", _invoke)
    first = service.plan("第一版立方体")
    second = service.plan("把它放大一点", project_id=first["project_id"])
    assert second["project_id"] == first["project_id"]
    user_msgs = [m["content"] for m in captured["messages"] if m["role"] == "user"]
    assert any("已有脚本" in msg for msg in user_msgs)


# ------------------------------------------------------------- script sandbox
MALICIOUS_SCRIPTS: list[tuple[str, str]] = [
    ("import os", "os"),
    ("import subprocess", "subprocess"),
    ("import urllib.request", "urllib"),
    ("import socket", "socket"),
    ("import pathlib", "pathlib"),
    ("import ctypes", "ctypes"),
    ("import importlib", "importlib"),
    ("open('blend.blend', 'w')", "open"),
    ("eval('1+1')", "eval"),
    ("exec('x=1')", "exec"),
    ("compile('x=1', '<x>', 'exec')", "compile"),
    ("getattr(bpy, 'data')", "getattr"),
    ("import os; os.system('echo hi')", "os"),
    ("bpy.data.objects.remove(bpy.context.active_object)", "remove"),
    ("bpy.data.materials.remove(bpy.data.materials[0])", "remove"),
    ("bpy.context.active_object.select_delete()", "delete"),
    ("bpy.ops.wm.open_mainfile(filepath='/tmp/x.blend')", "open_mainfile"),
    ("bpy.ops.wm.save_as_mainfile(filepath='/tmp/x.blend')", "save_as_mainfile"),
    ("bpy.ops.export_scene.gltf(filepath='/tmp/x.glb')", "gltf"),
    ("bpy.ops.import_scene.obj(filepath='/tmp/x.obj')", "import"),
    ("bpy.data.libraries.load('/tmp/lib.blend')", "libraries"),
    ('x = "https://example.com/asset.glb"', "https"),
    ('x = "file:///tmp/asset"', "file://"),
    ('x = "../../etc/passwd"', r"\.\."),
    ('x = "C:\\Users\\secret\\model.blend"', "盘符"),
    ("().__class__.__base__.__subclasses__()", "__class__"),
    ("x = bpy.__builtins__", "__builtins__"),
    ("x = getattr(bpy, '__class__')", "getattr"),
    ("ops = bpy.ops\nops.wm.read_factory_settings()", "ops"),
    ("bpy.ops.wm.__getattribute__('read_factory_settings')()", "getattribute"),
    ("x = bpy.ops", "ops"),
    ("x = lambda: 1", "Lambda"),
    ("def f():\n    return 1", "FunctionDef"),
    ("class X:\n    pass", "ClassDef"),
    ("x = bpy.ops.wm.read_factory_settings(use_empty=True)", "read_factory_settings"),
    ("x = __import__('os')", "__import__"),
    ("x = chr(47)", "chr"),
]


@pytest.mark.parametrize("code,keyword", MALICIOUS_SCRIPTS)
def test_malicious_scripts_rejected(service: Ai3dService, code: str, keyword: str) -> None:
    ok, reason = service._validate_script(code)
    assert ok is False, f"应当被拒绝：{code}"
    assert reason


def test_valid_script_passes_sandbox(service: Ai3dService) -> None:
    ok, reason = service._validate_script(VALID_CUBE_SCRIPT)
    assert ok, reason


# ------------------------------------------------------------- execution gates
def test_execute_requires_approval(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("立方体")
    with pytest.raises(Ai3dError, match="审批"):
        service.execute(plan["project_id"], plan["plan_id"], approved=False)


def test_execute_wrong_plan_id(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("立方体")
    with pytest.raises(Ai3dError, match="计划 ID"):
        service.execute(plan["project_id"], "does-not-match", approved=True)


def test_execute_requires_server_approval_token(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("审批令牌立方体")
    with pytest.raises(Ai3dError, match="审批令牌"):
        service.execute(plan["project_id"], plan["plan_id"], approved=True)
    approval = service.approve(plan["project_id"], plan["plan_id"])
    token = approval["approval_token"]
    # 伪造/错误令牌必须拒绝
    with pytest.raises(Ai3dError, match="审批状态"):
        service.execute(plan["project_id"], plan["plan_id"], approved=True, approval_token="forged-token")
    service.cancel(plan["project_id"])
    assert token


def test_approval_token_is_one_time(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    import local_ai_hub.lifecycle.services.ai_3d as module

    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("一次性令牌")
    approval = service.approve(plan["project_id"], plan["plan_id"])
    token = approval["approval_token"]

    class _FailProc(_FakeProc):
        pass

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: _FailProc(returncode=0))
    # 缺少产物 -> 失败已消耗令牌
    with pytest.raises(Ai3dError):
        service.execute(plan["project_id"], plan["plan_id"], approved=True, approval_token=token)
    with pytest.raises(Ai3dError, match="审批状态|待执行"):
        service.execute(plan["project_id"], plan["plan_id"], approved=True, approval_token=token)


def test_project_path_traversal_rejected(service: Ai3dService) -> None:
    for bad in ("../evil", "..\\evil", "C:/x", "/etc/passwd", "a/b"):
        with pytest.raises(Ai3dError):
            service.get_project(bad)
    with pytest.raises(Ai3dError):
        service.preview_path("../evil")


# ----------------------------------------------------- failure / cancel restore
class _FakeProc:
    def __init__(self, returncode: int = 1, blocking: bool = False) -> None:
        self.pid = 4321
        self._blocking = blocking
        self.stdout = io.StringIO("Blender 输出\n")
        self._returncode = returncode

    def poll(self) -> int:
        if self._blocking:
            return None
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def readline(self) -> str:
        if self._blocking:
            time.sleep(5)
        return ""


def _seed_existing_artifact(project_dir: Path) -> None:
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "model.blend").write_text("OLD-BLEND", encoding="utf-8")
    (project_dir / "generated_script.py").write_text("OLD SCRIPT", encoding="utf-8")


def test_execution_failure_restores_backup(
    monkeypatch: pytest.MonkeyPatch, service: Ai3dService, tmp_paths: Any
) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("立方体")
    project_dir = Path(service._project_dir(plan["project_id"]))
    _seed_existing_artifact(project_dir)

    import local_ai_hub.lifecycle.services.ai_3d as module

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: _FakeProc(returncode=1))

    with pytest.raises(Ai3dError, match="Blender 执行失败"):
        _execute_approved(service, plan["project_id"], plan["plan_id"])

    # 旧产物被恢复，失败日志保留
    assert (project_dir / "model.blend").read_text(encoding="utf-8") == "OLD-BLEND"
    assert (project_dir / "generated_script.py").read_text(encoding="utf-8") == "OLD SCRIPT"
    assert (project_dir / "logs" / "run.log").is_file()
    project = service.get_project(plan["project_id"])
    assert project["status"] == "failed"


def test_cancel_restores_backup(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("立方体")
    project_dir = Path(service._project_dir(plan["project_id"]))
    _seed_existing_artifact(project_dir)

    import threading

    event = threading.Event()
    event.set()  # 执行前即已取消

    with pytest.raises(Ai3dCancelled):
        _execute_approved(service, plan["project_id"], plan["plan_id"], cancel_event=event)

    assert (project_dir / "model.blend").read_text(encoding="utf-8") == "OLD-BLEND"
    project = service.get_project(plan["project_id"])
    assert project["status"] == "cancelled"


def test_timeout_restores_backup(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    # 直接写入内部配置，绕过对外 10s 下限，便于快速触发超时恢复路径。
    service._save_config({"blender_path": "", "model_ref": "", "timeout": 1})
    plan = service.plan("立方体")
    project_dir = Path(service._project_dir(plan["project_id"]))
    _seed_existing_artifact(project_dir)

    import local_ai_hub.lifecycle.services.ai_3d as module

    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: _FakeProc(blocking=True))

    with pytest.raises(Ai3dError, match="超时"):
        _execute_approved(service, plan["project_id"], plan["plan_id"])

    assert (project_dir / "model.blend").read_text(encoding="utf-8") == "OLD-BLEND"


# --------------------------------------------------------- real Blender integration
def _real_blender_path() -> str | None:
    for candidate in (r"D:\AItools\Blender\blender.exe",):
        if Path(candidate).is_file():
            return candidate
    return None


def test_real_blender_integration(monkeypatch: pytest.MonkeyPatch, service: Ai3dService) -> None:
    blender = _real_blender_path()
    if blender is None:
        pytest.skip("本机未发现 Blender，跳过真实 headless 集成测试")

    monkeypatch.setattr(
        service,
        "detect_blender",
        lambda: {"available": True, "path": blender, "version": "5.3.0", "source": "test", "error": None},
    )
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))
    plan = service.plan("真实 Blender 立方体")
    result = _execute_approved(service, plan["project_id"], plan["plan_id"])

    project_dir = Path(service._project_dir(plan["project_id"]))
    for filename in ("model.blend", "preview.png"):
        f = project_dir / filename
        assert f.is_file() and f.stat().st_size > 0, f"{filename} 未生成"
    assert result["status"] == "succeeded"
    # glb/obj 至少其一由导出算子产出（不同 Blender 版本算子可能不同）
    exports = result["exports"]
    assert "blend" in exports and "preview" in exports


# -------------------------------------------------------------------- API layer
def test_api_status_and_plan_endpoints(tmp_paths: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    service = _make_service(tmp_paths)
    _fake_blender_ok(monkeypatch, service)
    monkeypatch.setattr(service, "_invoke_llm", _fake_llm_returning(VALID_CUBE_SCRIPT))

    app = FastAPI()
    app.state.container = SimpleNamespace(paths=tmp_paths, workbench=service.c.workbench, ai_3d=service)
    from local_ai_hub.lifecycle.api.routes_ai_3d import router

    app.include_router(router, prefix="/api")
    client = TestClient(app)

    status = client.get("/api/ai3d/status").json()
    assert status["blender"]["available"] is True

    resp = client.post("/api/ai3d/plan", json={"prompt": "API 立方体"})
    assert resp.status_code == 200, resp.text
    plan = resp.json()
    assert plan["plan_id"]

    # 未审批执行 -> 400
    resp = client.post(
        "/api/ai3d/execute", json={"project_id": plan["project_id"], "plan_id": plan["plan_id"], "approved": False}
    )
    assert resp.status_code == 400

    # 越权预览 -> 400
    resp = client.get("/api/ai3d/projects/../evil/preview")
    assert resp.status_code in (400, 404)
