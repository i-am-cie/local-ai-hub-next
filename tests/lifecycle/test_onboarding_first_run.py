"""首启状态源一致性、续走/重置与失败条目回归（C-01 / C-05 / C-02 服务侧）。

状态源优先级：``onboarding.json``（status/step/choices/purposes...）是唯一事实源；
settings 的 ``onboarding.first_run_done`` 只是旧安装“已展示一次”的抑制标记，只在
用户明确跳过/完成时置位，重置时一并清空；向导刚打开时不落库。
"""

from __future__ import annotations

import json

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.services import discovery as disc_mod

from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def container(app_paths, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(disc_mod.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(disc_mod, "DEFAULT_MODEL_ROOTS", [])
    monkeypatch.setattr(disc_mod, "find_comfyui_roots", lambda paths, extra_roots=None: [])
    c = AppContainer(app_paths, hardware=StubHardwareDetector())
    c.settings.update({"scan": {"extra_roots": [], "probe_network": False}})
    c.toolchain = lambda refresh=False: []  # type: ignore[method-assign]
    yield c
    c.close()


def test_fresh_wizard_open_does_not_mark_first_run_done(container):
    ob = container.onboarding
    assert ob.should_auto_start() is True
    assert ob.should_resume() is False
    assert container.settings.onboarding_first_run_done() is False

    # 向导打开 / 进入进行中：用户尚未明确跳过或完成，首启标记仍不落库。
    ob.start()
    assert ob.should_auto_start() is False
    assert ob.should_resume() is True
    assert container.settings.onboarding_first_run_done() is False


def test_skip_and_complete_mark_done_and_reset_clears_both(container):
    ob = container.onboarding

    ob.start()
    ob.skip()
    assert ob.status()["status"] == "dismissed"
    assert ob.should_auto_start() is False and ob.should_resume() is False
    # 明确跳过才把首启“已展示”标记落库。
    assert container.settings.onboarding_first_run_done() is True

    ob.reset()
    assert ob.should_auto_start() is True
    assert ob.should_resume() is False
    # 重置后两套状态源一起回到未引导，可重新进入向导。
    assert container.settings.onboarding_first_run_done() is False
    state = ob.state()
    assert state["status"] == "not_started"
    assert state["purposes"] == [] and state["choices"] == {} and state["deployments"] == []

    # 完成路径同样落库。
    ob.start()
    ob.complete(force=True)
    assert ob.status()["status"] == "completed"
    assert container.settings.onboarding_first_run_done() is True
    ob.reset()
    assert container.settings.onboarding_first_run_done() is False


def test_interrupted_state_persists_choices_across_relaunch(container, app_paths):
    ob = container.onboarding
    ob.start()
    ob.set_purposes(["drama", "image"])
    ob.set_tier("balanced")
    ob.set_choice("text", "local")
    ob.set_step(2)

    # 模拟关窗 / 崩溃后重启：新容器从磁盘读回中断步骤与选择。
    container.close()
    again = AppContainer(app_paths, hardware=StubHardwareDetector())
    try:
        ob2 = again.onboarding
        assert ob2.should_resume() is True
        assert ob2.should_auto_start() is False
        resumed = ob2.state()
        assert resumed["step"] == 2
        assert resumed["purposes"] == ["drama", "image"]
        assert resumed["choices"] == {"text": "local"}
    finally:
        again.close()


def test_deploy_submit_failure_persists_error_and_surfaces_failed_row(container, monkeypatch):
    ob = container.onboarding
    plan = ob.plan("text-coding")
    next(c for c in plan["components"] if c["id"] == "text")

    def boom(mid, runtime=None, options=None):
        raise RuntimeError("network reset")

    monkeypatch.setattr(container.engine, "submit", boom)
    monkeypatch.setattr(container.engine, "resume", lambda dep_id: pytest.fail("resume must not be called"))

    result = ob.deploy("text-coding")
    assert result["created"] == []
    assert len(result["errors"]) == 1
    err = result["errors"][0]
    assert err["component_id"] == "text"
    assert "network reset" in err["error"]

    # 失败条目持久化；deployment_status 以 failed 行回传原因与建议，供向导行内展示。
    state = ob.state()
    assert state["deploy_errors"] and state["deploy_errors"][0]["component_id"] == "text"
    rows = ob.deployment_status()
    failed = [r for r in rows if r["status"] == "failed"]
    assert len(failed) == 1
    row = failed[0]
    assert row["component_id"] == "text"
    assert row["deployment_id"] == ""
    assert "network reset" in row["error"]
    assert row["hint"]


def test_resume_deployments_resumes_resumable_jobs(container, monkeypatch):
    ob = container.onboarding
    plan = ob.plan("text-coding")
    text_comp = next(c for c in plan["components"] if c["id"] == "text")
    model_id = str(text_comp["selected"]["model_id"])

    prior_id = "dep-text-old"
    ob.c.store.create_deployment(
        {
            "id": prior_id,
            "model_id": model_id,
            "model_name": model_id,
            "category": "text",
            "runtime": "ollama",
            "status": "failed",
            "progress": 0,
            "current_stage": None,
            "stages": [],
            "options": {},
            "error": "boom",
            "result": None,
            "log_path": "",
        }
    )
    state = ob.state()
    state["deployments"] = [
        {
            "component_id": "text",
            "component_title": "文本模型",
            "model_id": model_id,
            "model_name": model_id,
            "deployment_id": prior_id,
        }
    ]
    ob.state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    resumed: list[str] = []
    monkeypatch.setattr(
        container.engine,
        "resume",
        lambda dep_id: resumed.append(dep_id) or {"id": dep_id, "status": "queued"},
    )
    result = ob.resume_deployments("text")
    assert resumed == [prior_id]
    assert result["errors"] == []
