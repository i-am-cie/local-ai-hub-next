"""v0.22.0 feedback center: local HTTP API + CLI integration tests (offline).

The feedback core (service / store / models) lives in ``test_v0220_feedback_core.py``.
Here we exercise the FastAPI routes wired onto ``create_app`` and the
``local-ai-hub feedback`` CLI group. Triage / report modules may still be
landing in parallel; those two endpoints are covered with monkeypatched
service methods so the contract stays green while the underlying modules finish.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import local_ai_hub.service as service_module
from local_ai_hub.api import create_app
from local_ai_hub.cli import main
from local_ai_hub.config import AppPaths
from local_ai_hub.feedback.models import FeedbackError
from local_ai_hub.feedback.service import FeedbackService
from local_ai_hub.service import HubService


@pytest.fixture
def client(
    tmp_path: Path,
    reference_hardware: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    # Fully offline: never invoke real hardware / environment probes.
    monkeypatch.setattr(service_module, "detect_hardware", lambda: reference_hardware)
    monkeypatch.setattr(
        service_module,
        "disk_usage_for_path",
        lambda path, disks=None: reference_hardware["data_disk"],
    )
    monkeypatch.setattr(
        service_module,
        "detect_environment",
        lambda gpu=None, overrides=None: {"accelerator": gpu or {}, "tools": [], "ready_count": 0},
    )
    paths = AppPaths.resolve(data_dir=tmp_path)
    svc = HubService(paths=paths)
    app = create_app(service=svc)
    return TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"})


def _feedback(client: TestClient) -> FeedbackService:
    return client.app.state.service.feedback  # type: ignore[no-any-return]


# --------------------------------------------------------------------- API 配置
def test_feedback_config_get_and_put(client: TestClient) -> None:
    resp = client.get("/api/v1/feedback/config")
    assert resp.status_code == 200
    config = resp.json()
    assert config["backend"] == "local"
    assert config["remote_configured"] is False

    resp = client.put("/api/v1/feedback/config", json={"remote_url": ""})
    assert resp.status_code == 200
    assert resp.json()["backend"] == "local"


def test_feedback_config_invalid_values_422(client: TestClient) -> None:
    resp = client.put("/api/v1/feedback/config", json={"backend": "bogus"})
    assert resp.status_code == 422
    assert resp.json()["detail"]

    resp = client.put("/api/v1/feedback/config", json={"remote_url": "ftp://example.com/x"})
    assert resp.status_code == 422

    resp = client.put("/api/v1/feedback/config", json={"timeout_seconds": 99})
    assert resp.status_code == 422


def test_feedback_preview(client: TestClient) -> None:
    payload = {
        "type": "bug",
        "title": "预览标题：启动时偶发闪退",
        "description": "这是一条用于预览的反馈描述内容，长度满足最低要求。",
        "steps": "1. 打开软件；2. 等待首页加载",
    }
    resp = client.post("/api/v1/feedback/preview", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["payload"]["title"] == payload["title"]
    assert body["payload"]["type"] == "bug"
    assert body["backend"] == "local"
    assert isinstance(body["warnings"], list)


# --------------------------------------------------------------------- API 工单
def test_feedback_submit_list_get_status_flow(client: TestClient) -> None:
    submit_payload = {
        "type": "bug",
        "title": "列表里出现重复条目",
        "description": "刷新目录后同一模型出现两次，重启软件后仍存在。",
        "expected": "每个模型只出现一次",
        "actual": "重复展示了两次",
    }
    resp = client.post("/api/v1/feedback", json=submit_payload)
    assert resp.status_code == 200
    created = resp.json()
    ticket = created["ticket"]
    assert ticket.startswith("FB-")
    assert created["mode"] == "local"
    assert created["queued"] is False

    listed = client.get("/api/v1/feedback").json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["ticket"] == ticket
    # 响应不得泄露 lookup_token_hash / 内部回查令牌。
    assert "lookup_token_hash" not in item
    assert "client_lookup_token" not in item

    detail = client.get(f"/api/v1/feedback/{ticket}").json()
    assert detail["title"] == submit_payload["title"]
    assert detail["description"] == submit_payload["description"]

    status_resp = client.post(
        f"/api/v1/feedback/{ticket}/status",
        json={"status": "fixed", "note": "已在下一版本修复", "fix_version": "0.22.0"},
    )
    assert status_resp.status_code == 200
    updated = status_resp.json()
    assert updated["status"] == "fixed"
    assert updated["fix_version"] == "0.22.0"

    detail = client.get(f"/api/v1/feedback/{ticket}").json()
    assert detail["status"] == "fixed"


def test_feedback_submit_validation_error_422(client: TestClient) -> None:
    resp = client.post("/api/v1/feedback", json={"title": "短", "description": "描述内容过短不合法"})
    assert resp.status_code == 422
    assert resp.json()["detail"]


def test_feedback_unknown_ticket_404(client: TestClient) -> None:
    resp = client.get("/api/v1/feedback/FB-UNKNOWN-000000")
    assert resp.status_code == 404

    resp = client.post(
        "/api/v1/feedback/FB-UNKNOWN-000000/status",
        json={"status": "fixed"},
    )
    assert resp.status_code == 404


def test_feedback_sync(client: TestClient) -> None:
    resp = client.post("/api/v1/feedback/sync")
    assert resp.status_code == 200
    body = resp.json()
    assert "flushed" in body
    assert "refreshed" in body
    assert "errors" in body


# --------------------------------------------------------------------- API 账号
def test_feedback_account_unbind_and_oauth_guard(client: TestClient) -> None:
    resp = client.get("/api/v1/feedback/account")
    assert resp.status_code == 200
    assert resp.json()["bound"] is False

    resp = client.post("/api/v1/feedback/account/unbind")
    assert resp.status_code == 200

    # 未配置自建后端时，发起绑定必须返回中文指引，而不是伪造成功。
    resp = client.post("/api/v1/feedback/account/oauth/qq")
    assert resp.status_code == 400
    assert resp.json()["detail"]

    resp = client.post("/api/v1/feedback/account/oauth/wechat")
    assert resp.status_code == 400


# ----------------------------------------------------- API 分拣 / 报告（可替换）
def test_feedback_triage_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_result = {
        "generated_at": "2026-12-26T09:00:00Z",
        "total": 1,
        "kept": 1,
        "dropped": 0,
        "duplicate_count": 0,
        "items": [
            {
                "ticket": "FB-20261226-A1B2C3",
                "priority": "P1",
                "value_score": 82.0,
                "module": "catalog",
                "summary": "目录重复条目问题",
            }
        ],
    }
    monkeypatch.setattr(FeedbackService, "triage", lambda self, *, use_llm=False, llm_config=None: fake_result)

    resp = client.post("/api/v1/feedback/triage", json={"use_llm": False})
    assert resp.status_code == 200
    assert resp.json()["items"][0]["ticket"] == "FB-20261226-A1B2C3"


def test_feedback_triage_module_error_maps_400(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(self: Any, *, use_llm: bool = False, llm_config: Any = None) -> dict:
        raise FeedbackError("自动分拣模块不可用，请确认安装完整")

    monkeypatch.setattr(FeedbackService, "triage", _raise)
    resp = client.post("/api/v1/feedback/triage", json={"use_llm": False})
    assert resp.status_code == 400
    assert "分拣模块" in resp.json()["detail"]


def test_feedback_report_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FeedbackService, "report", lambda self, fmt="markdown": f"报告格式：{fmt}")

    resp = client.get("/api/v1/feedback/report?format=markdown")
    assert resp.status_code == 200
    body = resp.json()
    assert body["format"] == "markdown"
    assert body["content"] == "报告格式：markdown"

    resp = client.get("/api/v1/feedback/report?format=json")
    assert resp.status_code == 200
    assert resp.json()["format"] == "json"

    resp = client.get("/api/v1/feedback/report?format=xml")
    assert resp.status_code == 422


# --------------------------------------------------------------------- CLI 流程
def test_cli_feedback_submit_list_show_set_status(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "--data-dir",
            str(tmp_path),
            "feedback",
            "submit",
            "--title",
            "CLI 提交的反馈标题",
            "--description",
            "这是一条通过命令行提交的详细反馈描述内容。",
            "--json",
        ]
    )
    assert rc == 0
    submitted = json.loads(capsys.readouterr().out)
    ticket = submitted["ticket"]
    assert ticket.startswith("FB-")

    rc = main(["--data-dir", str(tmp_path), "feedback", "list", "--json"])
    assert rc == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["total"] == 1
    assert listed["items"][0]["ticket"] == ticket

    rc = main(["--data-dir", str(tmp_path), "feedback", "show", ticket, "--json"])
    assert rc == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["title"] == "CLI 提交的反馈标题"

    rc = main(
        [
            "--data-dir",
            str(tmp_path),
            "feedback",
            "set-status",
            ticket,
            "confirmed",
            "--note",
            "已确认",
            "--json",
        ]
    )
    assert rc == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["status"] == "confirmed"


def test_cli_feedback_config_and_llm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 隔离真实用户目录 / 环境变量：否则本机 settings.json 里已配置的 Supabase
    # 项目会让 --test 走 Supabase 健康探测并成功（真实联网），测试结果依赖本机状态。
    isolated = tmp_path / "isolated-home"
    isolated.mkdir()
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("LOCALAPPDATA", str(isolated))
    for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    rc = main(["--data-dir", str(tmp_path), "feedback", "config", "--json"])
    assert rc == 0
    config = json.loads(capsys.readouterr().out)
    assert config["backend"] == "local"

    # 未配置远程地址时连通性探测返回失败，退出码非 0 且提示中文。
    rc = main(["--data-dir", str(tmp_path), "feedback", "config", "--test"])
    assert rc == 1
    assert "失败" in capsys.readouterr().out

    rc = main(
        [
            "--data-dir",
            str(tmp_path),
            "feedback",
            "llm",
            "--base-url",
            "http://127.0.0.1:9000/v1",
            "--model",
            "m-test-01",
            "--api-key",
            "sk-secret-123456789abc",
            "--json",
        ]
    )
    assert rc == 0
    llm = json.loads(capsys.readouterr().out)
    assert llm["base_url"] == "http://127.0.0.1:9000/v1"
    assert llm["model"] == "m-test-01"
    assert "sk-secret-123456789abc" not in (llm["api_key_masked"] or "")

    rc = main(["--data-dir", str(tmp_path), "feedback", "llm", "--json"])
    assert rc == 0
    again = json.loads(capsys.readouterr().out)
    assert again["api_key_masked"]


def test_cli_feedback_triage_and_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_triage = {
        "generated_at": "2026-12-26T09:00:00Z",
        "total": 1,
        "kept": 1,
        "dropped": 0,
        "duplicate_count": 0,
        "items": [
            {
                "ticket": "FB-20261226-B2C3D4",
                "priority": "P2",
                "value_score": 60.0,
                "module": "ui",
                "summary": "界面配色对比度偏低",
            }
        ],
    }
    monkeypatch.setattr(FeedbackService, "triage", lambda self, *, use_llm=False, llm_config=None: fake_triage)
    monkeypatch.setattr(FeedbackService, "report", lambda self, fmt="markdown": f"# 报告 {fmt}")

    rc = main(["--data-dir", str(tmp_path), "feedback", "triage", "--json"])
    assert rc == 0
    triage = json.loads(capsys.readouterr().out)
    assert triage["items"][0]["ticket"] == "FB-20261226-B2C3D4"

    report_file = tmp_path / "report.md"
    rc = main(["--data-dir", str(tmp_path), "feedback", "report", "--output", str(report_file)])
    assert rc == 0
    assert report_file.read_text(encoding="utf-8") == "# 报告 markdown"


def test_cli_feedback_account_and_unbind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--data-dir", str(tmp_path), "feedback", "account"])
    assert rc == 0
    assert "未绑定" in capsys.readouterr().out

    rc = main(["--data-dir", str(tmp_path), "feedback", "unbind"])
    assert rc == 0
    assert "已解除" in capsys.readouterr().out


def test_cli_feedback_error_nonzero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # 服务层校验失败（未知工单）：统一错误处理返回非 0 且提示中文。
    rc = main(["--data-dir", str(tmp_path), "feedback", "show", "FB-NOPE-000000"])
    assert rc == 2
    assert "未找到" in capsys.readouterr().err

    # 缺少必填参数：argparse 直接以退出码 2 退出。
    with pytest.raises(SystemExit) as exc:
        main(["--data-dir", str(tmp_path), "feedback", "submit", "--description", "缺少标题的描述内容"])
    assert exc.value.code == 2

    # 非法子命令：argparse 直接以退出码 2 退出。
    with pytest.raises(SystemExit) as exc:
        main(["--data-dir", str(tmp_path), "feedback", "bogus"])
    assert exc.value.code == 2
