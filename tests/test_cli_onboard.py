"""CLI tests for ``local-ai-hub onboard ...`` (terminal access to the onboarding wizard)."""

from __future__ import annotations

import json

from local_ai_hub import cli


class _FakeOnboarding:
    _purposes: list[str] = []
    _tier = ""

    def state(self):
        return {
            "status": "not_started",
            "route_id": "",
            "step": 0,
            "total_steps": 6,
            "steps": ["硬件体检", "本机检测", "选择路线", "挑选组件", "安装部署", "完成接入"],
            "choices": {},
            "should_auto_start": True,
            "purposes": list(self._purposes),
            "tier": self._tier,
            "tier_choice": self._tier,
            "tier_auto": True,
            "recommended_tier_id": "balanced",
            "next_steps": [],
        }

    def reset(self):
        return self.state()

    def detect(self, refresh=False):
        return {
            "hardware": {
                "tier": "mainstream",
                "tier_label": "8GB 主流级",
                "gpu_name": "RTX 5060 Laptop",
                "vram_total_gb": 8.0,
                "vram_free_gb": 6.5,
                "ram_total_gb": 15.7,
                "tier_hint": "x",
            },
            "tools": [
                {
                    "id": "cuda",
                    "name": "CUDA",
                    "status": "ready",
                    "role": "GPU 加速驱动",
                    "path": "C:/cuda",
                    "detail": "",
                },
                {
                    "id": "llama_cpp",
                    "name": "llama.cpp",
                    "status": "ready",
                    "role": "本地文本模型服务",
                    "path": "D:/llm/llama-server.exe",
                    "detail": "",
                },
            ],
            "models": [
                {
                    "name": "seedvr2_7b_int8_convrot",
                    "category": "upscale",
                    "role": "视频/图像超分模型",
                    "description": "把低分辨率视频放大到 2 倍。",
                    "size_gb": 8.33,
                }
            ],
            "totals": {"models": 1, "standalone_models": 1, "size_gb": 8.33, "tools_ready": 2, "tools_total": 2},
            "categories": [],
        }

    def routes(self):
        return [
            {
                "id": "drama",
                "name": "AI 漫剧创作全套",
                "tagline": "文本+图像+视频+超分+配音",
                "coverage": {"ready": 2, "total": 6, "required_ready": 1, "required_total": 3},
                "recommended": True,
                "components": [],
            }
        ]

    def plan(self, route_id=None, *, detected=None, purpose_ids=None):
        return {
            "route": {"id": route_id or "drama", "name": "AI 漫剧创作全套"},
            "components": [
                {
                    "id": "text",
                    "title": "文本大模型",
                    "category": "text",
                    "required": True,
                    "status": "ready",
                    "selected": {"label": "复用本机 · Qwen4-35B"},
                    "options": [
                        {
                            "key": "local:x",
                            "label": "复用本机 · Qwen4-35B",
                            "kind": "local",
                            "size_gb": 31.99,
                            "usable": True,
                        }
                    ],
                    "note": "",
                },
                {
                    "id": "3d",
                    "title": "3D 生成",
                    "category": "3d",
                    "required": False,
                    "status": "manual",
                    "selected": None,
                    "options": [],
                    "note": "该品类暂无自动部署源",
                },
            ],
            "totals": {
                "ready": 1,
                "deploy": 0,
                "skipped": 0,
                "manual": 1,
                "unavailable": 0,
                "download_gb": 0.0,
                "eta_minutes": 0.0,
                "disk_free_gb": 22.8,
                "disk_mount": "D:\\",
            },
            "warnings": ["D 盘剩余空间偏紧"],
            "choices": {},
            "deployments": [],
        }

    def set_route(self, route_id):
        return self.state()

    def deploy(self, route_id=None, *, component_id=None, purpose_ids=None):
        return {"created": [], "skipped": [{"name": "Qwen4-35B", "reason": "本机已安装，直接复用"}], "errors": []}

    def set_purposes(self, purpose_ids, tier=None):
        type(self)._purposes = list(purpose_ids)
        if tier is not None:
            type(self)._tier = tier
        return self.state()

    def set_tier(self, tier):
        type(self)._tier = tier or ""
        return self.state()

    def set_choice(self, component_id, option_key):
        return self.state()

    def complete(self, route_id=None, *, force=False):
        return self.state()

    def verify(self):
        return {"verified": True, "items": [], "blocking": [], "plan_id": "fake"}

    def cancel_deployments(self, component_id=None):
        return {"cancelled": [], "errors": []}

    def pause_deployments(self, component_id=None):
        return {"paused": [], "errors": []}

    def save_plan(self):
        return {"plan": {"plan_id": "fake"}}

    def export_plan(self):
        return {"plan": {"plan_id": "fake", "selected_purpose_ids": list(self._purposes)}}

    def saved_plan(self):
        return None

    def import_plan(self, payload):
        return self.state()

    def restore_plan(self):
        return self.state()

    def recheck_tools(self, tool_id=None):
        return {"resolved": [], "still_missing": [], "tools": [], "plan": None}


class _FakeContainer:
    def __init__(self) -> None:
        self.onboarding = _FakeOnboarding()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _patch_container(monkeypatch):
    containers: list[_FakeContainer] = []

    def _build(paths):
        container = _FakeContainer()
        containers.append(container)
        return container

    monkeypatch.setattr("local_ai_hub.lifecycle_bridge.build_lifecycle_container", _build)
    return containers


def test_cli_onboard_report_text_and_json(tmp_path, capsys, monkeypatch):
    containers = _patch_container(monkeypatch)
    assert cli.main(["--data-dir", str(tmp_path), "onboard", "report"]) == 0
    out = capsys.readouterr().out
    assert "=== 硬件 ===" in out and "=== 工具链 ===" in out and "=== 已发现的本机模型与组件 ===" in out
    assert "llama.cpp" in out and "本地文本模型服务" in out
    assert "seedvr2_7b_int8_convrot" in out and "视频/图像超分模型" in out and "把低分辨率视频放大到 2 倍" in out
    assert containers[-1].closed is True

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "report", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["hardware"]["tier"] == "mainstream" and payload["models"][0]["role"].startswith("视频")


def test_cli_onboard_routes_plan_deploy_state(tmp_path, capsys, monkeypatch):
    _patch_container(monkeypatch)
    assert cli.main(["--data-dir", str(tmp_path), "onboard"]) == 0  # default action = report
    capsys.readouterr()

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "routes"]) == 0
    out = capsys.readouterr().out
    assert "★ drama" in out and "AI 漫剧创作全套" in out

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "plan", "--route", "drama"]) == 0
    out = capsys.readouterr().out
    assert "复用本机 · Qwen4-35B" in out and "需部署 0" in out and "D 盘剩余空间偏紧" in out

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "deploy", "--route", "drama", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["created"] == [] and payload["skipped"][0]["reason"] == "本机已安装，直接复用"

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "state", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "not_started"

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "reset"]) == 0
    assert "已重置环境引导记录" in capsys.readouterr().out

    # plan/deploy without --route is a clear usage error (exit code 2).
    assert cli.main(["--data-dir", str(tmp_path), "onboard", "plan"]) == 2
    assert "--route" in capsys.readouterr().err


def test_cli_onboard_v2_actions(tmp_path, capsys, monkeypatch):
    _patch_container(monkeypatch)

    assert (
        cli.main(
            [
                "--data-dir",
                str(tmp_path),
                "onboard",
                "purposes",
                "--purposes",
                "drama,image",
                "--tier",
                "light",
                "--json",
            ]
        )
        == 0
    )
    state = json.loads(capsys.readouterr().out)
    assert state["purposes"] == ["drama", "image"]

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "tier", "--tier", "high", "--json"]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["tier"] == "high"

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "plan", "--purposes", "drama", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["route"]["id"] == "drama"

    # 选过用途后，plan / deploy 可以不带 --route/--purposes，直接沿用已选用途。
    assert cli.main(["--data-dir", str(tmp_path), "onboard", "plan", "--json"]) == 0
    auto_plan = json.loads(capsys.readouterr().out)
    assert auto_plan["route"]["id"] == "drama"
    assert cli.main(["--data-dir", str(tmp_path), "onboard", "deploy", "--json"]) == 0
    assert "created" in json.loads(capsys.readouterr().out)

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "verify", "--json"]) == 0
    verify = json.loads(capsys.readouterr().out)
    assert "verified" in verify and "blocking" in verify

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "cancel", "--component", "text", "--json"]) == 0
    assert "cancelled" in json.loads(capsys.readouterr().out)

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "pause", "--component", "text", "--json"]) == 0
    assert "paused" in json.loads(capsys.readouterr().out)

    # save / restore keep the persisted snapshot; legacy aliases still work.
    assert cli.main(["--data-dir", str(tmp_path), "onboard", "save-plan", "--json"]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["plan"]["plan_id"]

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "restore", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "not_started"

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "recheck", "--tool", "ollama", "--json"]) == 0
    recheck = json.loads(capsys.readouterr().out)
    assert "resolved" in recheck and "still_missing" in recheck

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "complete", "--force", "--json"]) == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["status"] == "not_started"  # fake service echoes the state dict


def test_cli_onboard_export_import_roundtrip_chinese_dir(tmp_path, capsys, monkeypatch):
    _patch_container(monkeypatch)
    work = tmp_path / "中文目录"
    work.mkdir()
    out_file = work / "计划.json"

    assert (
        cli.main(
            [
                "--data-dir",
                str(tmp_path),
                "onboard",
                "purposes",
                "--purposes",
                "image,video",
                "--tier",
                "balanced",
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "export", "--out", str(out_file), "--json"]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["plan"]["plan_id"]
    on_disk = json.loads(out_file.read_text(encoding="utf-8"))
    assert on_disk["plan"]["selected_purpose_ids"] == ["image", "video"]

    assert cli.main(["--data-dir", str(tmp_path), "onboard", "import", "--in", str(out_file), "--json"]) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["purposes"] == ["image", "video"]
