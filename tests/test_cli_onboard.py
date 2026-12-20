"""CLI tests for ``local-ai-hub onboard ...`` (terminal access to the onboarding wizard)."""

from __future__ import annotations

import json

from local_ai_hub import cli


class _FakeOnboarding:
    def state(self):
        return {
            "status": "not_started",
            "route_id": "",
            "step": 0,
            "total_steps": 6,
            "steps": ["硬件体检", "本机检测", "选择路线", "挑选组件", "安装部署", "完成接入"],
            "choices": {},
            "should_auto_start": True,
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

    def plan(self, route_id):
        return {
            "route": {"id": route_id, "name": "AI 漫剧创作全套"},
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

    def deploy(self, route_id):
        return {"created": [], "skipped": [{"name": "Qwen4-35B", "reason": "本机已安装，直接复用"}], "errors": []}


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
