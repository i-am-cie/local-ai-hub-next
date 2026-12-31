"""Offline pipeline tests for the AI comic-drama engine.

All fixtures run under ``tmp_path``; no real network, subprocess or user data is
touched.  Real adapters are exercised through injected HTTP seams / runner
callables monkeypatched in the tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from local_ai_hub.drama import adapters, models, pipeline
from local_ai_hub.drama.models import DramaNotFound, DramaStateError
from local_ai_hub.drama.providers import ProviderError, ProviderRegistry
from local_ai_hub.drama.service import DramaService


# --------------------------------------------------------------------- helpers
@pytest.fixture
def service(tmp_path: Path) -> DramaService:
    return DramaService(data_dir=tmp_path)


def _create_project(service: DramaService, *, title: str = "夜归", genre: str = "urban") -> dict[str, Any]:
    return service.create_project({"title": title, "genre": genre, "logline": "末班车上的一场对峙"})


def _all_artifacts(project: dict[str, Any]) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for _episode, _scene, shot in models.iter_shots(project):
        for stage, state in (shot.get("stages") or {}).items():
            artifact = state.get("artifact") if isinstance(state, dict) else None
            if isinstance(artifact, dict) and artifact.get("path"):
                found.append((str(shot.get("id")), stage, str(artifact["path"])))
    return found


def _read_asset(service: DramaService, project_id: str, rel: str) -> bytes:
    return service.store.read_asset(project_id, rel)


# ------------------------------------------------------------------- fakes
class FailingProvider:
    """Provider that always raises to exercise failure isolation."""

    kind = "image"

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        raise ProviderError("模拟的真实服务失败")


class FakeLLMProvider:
    """Injected storyboard provider; returns a fixed board or raises."""

    kind = "llm"

    def __init__(self, storyboard: dict[str, Any] | None = None, raise_exc: Exception | None = None) -> None:
        self._storyboard = storyboard
        self._exc = raise_exc

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._exc is not None:
            raise self._exc
        return {
            "status": "done",
            "simulated": False,
            "provider": "llm:fake",
            "storyboard": self._storyboard,
            "data": {"usage": {"total_tokens": 10}},
        }


class FakeImageProvider:
    """Writes a real placeholder bytes file through the store."""

    kind = "image"

    def __init__(self, service: DramaService) -> None:
        self.service = service

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        shot = request.get("shot") or {}
        rel = f"assets/shots/{shot.get('id') or 'shot'}/keyframe.png"
        path = self.service.store.write_asset(request["project_id"], rel, b"\x89PNG fake bytes")
        artifact = {
            "kind": "image",
            "path": path,
            "mime": "image/png",
            "simulated": False,
            "provider": "comfyui:fake",
        }
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": "comfyui:fake",
            "data": {"files": [artifact]},
        }


class FakeVoiceProvider:
    """Writes mp3 bytes per voice line through the store."""

    kind = "voice"

    def __init__(self, service: DramaService) -> None:
        self.service = service

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        lines = request.get("lines") or []
        if not lines:
            return {
                "status": "skipped",
                "artifact": None,
                "simulated": False,
                "provider": "tts:fake",
                "note": "无对白行",
            }
        shot = request.get("shot") or {}
        files: list[dict[str, Any]] = []
        for index, line in enumerate(lines, start=1):
            rel = f"assets/shots/{shot.get('id')}/voice_{index}.mp3"
            files.append(
                {
                    "path": self.service.store.write_asset(request["project_id"], rel, b"ID3 fake mp3"),
                    "mime": "audio/mpeg",
                    "text": str(line.get("text") or ""),
                }
            )
        artifact = {
            "kind": "audio",
            "path": files[0]["path"],
            "mime": "audio/mpeg",
            "simulated": False,
            "provider": "tts:fake",
        }
        return {
            "status": "done",
            "artifact": artifact,
            "simulated": False,
            "provider": "tts:fake",
            "data": {"files": files, "lines": lines},
        }


# ----------------------------------------------------------- 1. placeholder run
def test_full_placeholder_run_writes_artifacts_and_task_records(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]

    result = service.continue_project(project_id, idempotency_key="run-1")

    task = service.get_task(result["id"])
    assert task["project_id"] == project_id
    assert any(t["id"] == task["id"] for t in service.list_tasks(project_id))
    logs = service.task_logs(task["id"])
    assert logs, "任务日志应落盘"

    reloaded = service.get_project(project_id)
    progress = models.project_progress(reloaded)
    assert progress["percent"] == 100

    artifacts = _all_artifacts(reloaded)
    assert artifacts, "每个阶段都应留下 artifact"
    for _shot_id, _stage, rel in artifacts:
        assert service.store.resolve_asset(project_id, rel).is_file(), f"资产文件应存在：{rel}"

    checklist_rel = "exports/checklist.json"
    assert service.store.resolve_asset(project_id, checklist_rel).is_file()
    checklist = json.loads(_read_asset(service, project_id, checklist_rel).decode("utf-8"))
    assert checklist["project_id"] == project_id
    subtitle_files = list(service.store.project_dir(project_id).glob("exports/*subtitles.srt"))
    assert subtitle_files, "应生成字幕文件"


def test_skip_stages_marks_whitebox_skipped_and_keeps_progress(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]

    result = service.continue_project(project_id, skip_stages=["whitebox"])

    assert result["status"] == "succeeded"
    reloaded = service.get_project(project_id)
    shots = [shot for _e, _s, shot in models.iter_shots(reloaded)]
    assert shots
    for shot in shots:
        stages = shot.get("stages") or {}
        whitebox = stages.get("whitebox") or {}
        assert whitebox.get("status") == "skipped"
        assert whitebox.get("artifact") is None
        assert (stages.get("keyframe") or {}).get("status") in {"done", "preview"}
    assert models.project_progress(reloaded)["percent"] == 100
    assert any("按当前流程设置省略" in str(item.get("message") or "") for item in service.task_logs(result["id"]))


# ------------------------------------------------- 2. idempotency / resume / force
def test_idempotent_replay_resume_and_force_rerun(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]

    first = service.continue_project(project_id, idempotency_key="idem-1")
    assert not first.get("idempotent_replay")

    replay = service.continue_project(project_id, idempotency_key="idem-1")
    assert replay.get("idempotent_replay") is True

    # 无幂等键续跑：已完成阶段默认跳过，不应失败。
    second = service.continue_project(project_id)
    assert second["status"] in {"succeeded", "partial"}

    # force=True 重跑全部已完成阶段。
    forced = service.continue_project(project_id, force=True)
    assert forced["status"] in {"succeeded", "partial"}


# ----------------------------------------------------- 3. run_shot scope filter
def test_run_shot_only_reruns_target_shot_and_stage(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]
    service.continue_project(project_id)

    shots = [shot for _e, _s, shot in models.iter_shots(service.get_project(project_id))]
    assert len(shots) >= 2
    target = shots[0]
    other = shots[1]

    def snapshot(shot_id: str) -> dict[str, str]:
        current = service.get_project(project_id)
        for _e, _s, shot in models.iter_shots(current):
            if shot.get("id") == shot_id:
                stage_state = (shot.get("stages") or {}).get("keyframe") or {}
                artifact = stage_state.get("artifact") or {}
                return {"path": str(artifact.get("path") or ""), "attempts": str(stage_state.get("attempts") or 0)}
        return {}

    before_other = snapshot(str(other["id"]))
    result = service.run_shot(project_id, str(target["id"]), stages=["keyframe"])

    assert result["requested_stages"] == ["keyframe"]
    after_target = snapshot(str(target["id"]))
    after_other = snapshot(str(other["id"]))
    assert after_target["attempts"] != "0"
    assert after_other == before_other, "其他镜头的关键帧阶段不应被重跑"


# ------------------------------------------- 4. failure isolation / rerun failed
def test_failure_isolation_then_rerun_failed(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]

    service.providers.override("image", FailingProvider())
    failed_run = service.continue_project(project_id)
    assert failed_run["status"] in {"partial", "failed"}

    reloaded = service.get_project(project_id)
    failed_shots = [shot for _e, _s, shot in models.iter_shots(reloaded) if shot.get("status") == "failed"]
    assert failed_shots, "失败镜头应被标记为 failed"

    service.providers.clear_override("image")
    rerun = service.rerun_failed(project_id)
    assert rerun["status"] == "succeeded"
    assert rerun["result"]["failed"] == 0

    # 没有失败项时给出明确提示。
    clean = service.rerun_failed(project_id)
    assert clean["status"] == "succeeded"
    assert "没有失败" in clean["result"]["message"]


# ------------------------------------------------------- 5. LLM success / fallback
def test_llm_storyboard_success_and_template_fallback(service: DramaService) -> None:
    board: dict[str, Any] = {
        "episodes": [
            {
                "id": "ep-llm",
                "scenes": [{"id": "sc-llm", "shots": [{"id": "sh-llm", "title": "开场对峙", "duration_sec": 4.0}]}],
            }
        ]
    }
    project = _create_project(service)
    project_id = project["id"]
    service.providers.override("llm", FakeLLMProvider(storyboard=board))
    service.continue_project(project_id, force=True)

    reloaded = service.get_project(project_id)
    script_state = reloaded["pipeline"]["script"]
    assert script_state["status"] == "done"
    assert script_state["simulated"] is False
    episodes = reloaded["episodes"]
    assert episodes and episodes[0]["scenes"]

    # 抛错 / 返回垃圾：回退内置题材模板，阶段 preview 并带降级说明。
    fallback_project = service.create_project({"title": "回退例", "genre": "urban", "logline": "测试回退"})
    service.providers.override("llm", FakeLLMProvider(raise_exc=ProviderError("连接被拒绝")))
    service.continue_project(fallback_project["id"], force=True)
    fallback_state = service.get_project(fallback_project["id"])["pipeline"]["script"]
    assert fallback_state["status"] == "preview"
    assert "回退" in fallback_state["note"]

    garbage = service.create_project({"title": "垃圾例", "genre": "urban", "logline": "测试垃圾"})
    service.providers.override("llm", FakeLLMProvider(storyboard={"episodes": []}))
    service.continue_project(garbage["id"], force=True)
    garbage_state = service.get_project(garbage["id"])["pipeline"]["script"]
    assert garbage_state["status"] == "preview"
    assert "回退" in garbage_state["note"]


# --------------------------------------------- 6. real image / voice artifacts
def test_real_image_and_voice_artifacts_marked_done(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]
    service.providers.override("image", FakeImageProvider(service))
    service.providers.override("voice", FakeVoiceProvider(service))

    service.continue_project(project_id)

    reloaded = service.get_project(project_id)
    image_done = voice_done = 0
    for _e, _s, shot in models.iter_shots(reloaded):
        stages = shot.get("stages") or {}
        keyframe = stages.get("keyframe") or {}
        voice = stages.get("voice") or {}
        if keyframe.get("artifact") and not keyframe.get("simulated"):
            image_done += 1
            assert keyframe["artifact"]["path"].endswith(".png")
        if voice.get("artifact") and not voice.get("simulated"):
            voice_done += 1
            assert voice["artifact"]["path"].endswith(".mp3")
    assert image_done >= 1
    assert voice_done >= 1

    checklist = service.export_checklist(project_id)
    shots = [shot for episode in checklist["episodes"] for shot in episode["shots"]]
    real_image = [shot for shot in shots if not shot["stages"]["keyframe"]["simulated"]]
    assert real_image, "真实图片镜头应在清单中标记为非占位"


# ----------------------------- 7. voice skipped / upscale plan defaults
def test_voice_skipped_for_silent_shot_and_upscale_plan(service: DramaService) -> None:
    project = _create_project(service)
    project_id = project["id"]
    service.continue_project(project_id)

    reloaded = service.get_project(project_id)
    silent = None
    spoken = None
    for _e, _s, shot in models.iter_shots(reloaded):
        if not shot.get("dialogue") and not shot.get("inner_monologue"):
            silent = shot
        else:
            spoken = shot
    assert spoken is not None

    if silent is not None:
        voice_state = (silent.get("stages") or {}).get("voice") or {}
        assert voice_state.get("status") == "skipped"

    # 超分默认 SeedVR2 7B(int8) 960x540 → 1920x1080，计划写入 upscale_plan.json。
    for _e, _s, shot in models.iter_shots(reloaded):
        plan_path = f"assets/shots/{shot['id']}/upscale_plan.json"
        assert service.store.resolve_asset(project_id, plan_path).is_file()
        plan = json.loads(_read_asset(service, project_id, plan_path).decode("utf-8"))
        assert plan["from"] == [960, 540]
        assert plan["to"] == [1920, 1080]
        assert "SeedVR2" in plan["model"]
        assert plan["engine"] == "seedvr2"


# ------------------------------------------------------- 8. capabilities
def _fake_workbench(running: bool) -> Any:
    class _Workbench:
        def comfyui_status(self) -> dict[str, Any]:
            return {"running": running, "url": "http://127.0.0.1:8188"}

        def list_models(self) -> list[dict[str, Any]]:
            return []

    return _Workbench()


class _FakeContainer:
    def __init__(self, workbench: Any) -> None:
        self.workbench = workbench
        self.paths = None


def test_capabilities_offline_all_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    svc = DramaService(container=_FakeContainer(_fake_workbench(False)), data_dir=tmp_path)
    caps = svc.capabilities()
    assert caps["offline_mode"] is True
    assert caps["preview_mode"] is True
    for kind in models.PROVIDER_KINDS:
        assert caps[kind]["available"] is False
        assert caps[kind]["hint"]


def test_capabilities_detects_comfy_pack_and_llm(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    svc = DramaService(container=_FakeContainer(_fake_workbench(True)), data_dir=tmp_path)
    registry: ProviderRegistry = svc.providers

    def packs() -> list[dict[str, Any]]:
        return [
            {
                "id": "fake-image-pack",
                "name": "Fake 图像包",
                "stage": "keyframe",
                "workflow": {"1": {"class_type": "CheckpointLoaderSimple", "inputs": {}}},
            }
        ]

    monkeypatch.setattr(registry, "_workflow_packs", packs)
    monkeypatch.setattr(
        registry, "_detect_llm", lambda: {"id": "ep-1", "name": "本地模型", "model": "qwen", "protocol": "openai"}
    )

    caps = registry.capabilities()
    assert caps["llm"]["available"] is True
    assert caps["llm"]["provider"] == "endpoint:ep-1"
    assert caps["image"]["available"] is True
    assert caps["image"]["provider"] == "comfyui:fake-image-pack"

    provider = registry.resolve("image", None)
    assert provider is not None
    assert provider.provider_id == "comfyui:fake-image-pack"

    # placeholder 模式下 resolve 返回 None。
    placeholder_project: dict[str, Any] = {
        "settings": {"providers": {"image": {"mode": "placeholder"}}},
        "episodes": [],
    }
    assert registry.resolve("image", placeholder_project) is None

    # ComfyUI 运行但未绑定工作流包时给出明确说明（v0.20 起改为面向普通用户的人话文案）。
    monkeypatch.setattr(registry, "_workflow_packs", lambda: [])
    registry.invalidate()
    no_pack_caps = registry.capabilities()
    assert no_pack_caps["image"]["available"] is False
    assert "还没给" in no_pack_caps["image"]["detail"]
    assert "指定工作流" in no_pack_caps["image"]["detail"]


# ------------------------------------------------------- 9. adapter persistence
def test_register_adapter_persists_and_resolves_tts(service: DramaService) -> None:
    entry = service.register_adapter(
        "voice",
        "my-tts",
        {"base_url": "http://tts.local/v1", "model": "voice-1", "voice": "narrator"},
    )
    assert entry["kind"] == "voice"
    adapters_path = service.store.root / "adapters.json"
    assert adapters_path.is_file()
    saved = json.loads(adapters_path.read_text(encoding="utf-8"))
    assert "my-tts" in saved
    assert service.list_adapters() == list(saved.values())

    project = {"settings": {"providers": {"voice": {"adapter": "my-tts"}}}, "episodes": []}
    provider = service.providers.resolve("voice", project)
    assert isinstance(provider, adapters.OpenAITTSProvider)
    assert provider.provider_id == "tts:my-tts"


# ----------------------------- 10. adapter success / failure paths (no real IO)
def test_openai_text_provider_success_and_failure(service: DramaService) -> None:
    record = {"id": "ep-1", "base_url": "http://llm.local/v1", "model": "qwen", "models": []}

    def chat_ok(endpoint: str, model: str, messages: list[dict[str, str]], *, timeout: float) -> dict[str, Any]:
        return {"content": '```json\n{"episodes":[{"scenes":[{"shots":[{}]}]}]}\n```', "usage": {"total_tokens": 12}}

    ok = adapters.OpenAICompatibleTextProvider(service, record, chat_fn=chat_ok)
    result = ok.execute({"task": "storyboard", "prompt": "写个开场", "project": {"settings": {}}})
    assert result["status"] == "done"
    assert result["simulated"] is False
    assert result["storyboard"]["episodes"]

    garbage = adapters.OpenAICompatibleTextProvider(service, record, chat_fn=lambda *a, **k: {"content": "not json"})
    with pytest.raises(ProviderError):
        garbage.execute({"task": "storyboard", "prompt": "x", "project": {"settings": {}}})

    def chat_fail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("connection reset")

    failing = adapters.OpenAICompatibleTextProvider(service, record, chat_fn=chat_fail)
    with pytest.raises(ProviderError, match="文本模型调用失败"):
        failing.execute({"task": "storyboard", "prompt": "x", "project": {"settings": {}}})


def test_comfyui_provider_success_and_failure(service: DramaService) -> None:
    pack = {
        "id": "p1",
        "stage": "keyframe",
        "workflow": {
            "1": {"class_type": "LoadImage", "inputs": {"image": "{{image}}"}},
            "2": {"class_type": "KSampler", "inputs": {"prompt": "{{prompt}}", "width": "{{width}}"}},
        },
    }
    submitted: dict[str, Any] = {}

    def post_json(url: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        submitted["prompt"] = payload["prompt"]
        return {"prompt_id": "pid-1"}

    def get_json(url: str, **kwargs: Any) -> dict[str, Any]:
        return {"pid-1": {"outputs": {"5": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}}}}

    def get_bytes(url: str, **kwargs: Any) -> bytes:
        return b"\x89PNG downloaded bytes"

    provider = adapters.ComfyUIWorkflowProvider(
        service,
        pack,
        endpoint="http://127.0.0.1:8188",
        post_json=post_json,
        get_json=get_json,
        get_bytes=get_bytes,
    )

    project = _create_project(service)
    shot_id = next(shot["id"] for _e, _s, shot in models.iter_shots(project))
    request = {
        "project_id": project["id"],
        "shot": {"id": shot_id},
        "prompt": "雨夜少女",
        "negative_prompt": "模糊",
        "width": 960,
        "height": 540,
    }
    result = provider.execute(request)
    assert result["status"] == "done"
    assert result["simulated"] is False
    artifact = result["artifact"]
    assert artifact["kind"] == "image"
    assert service.store.resolve_asset(project["id"], artifact["path"]).is_file()
    assert submitted["prompt"]["2"]["inputs"]["prompt"] == "雨夜少女"

    def post_fail(url: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("comfy down")

    provider._post = post_fail  # type: ignore[method-assign]
    with pytest.raises(ProviderError, match="提交 ComfyUI 工作流失败"):
        provider.execute(request)


def test_tts_provider_success_and_failure(service: DramaService) -> None:
    cfg = {"base_url": "http://tts.local/v1", "model": "voice-1", "voice": "narrator"}
    provider = adapters.OpenAITTSProvider(service, cfg)
    provider._post_bytes = lambda url, body, **kwargs: b"mp3 payload"  # type: ignore[method-assign]

    project = _create_project(service)
    shot_id = next(shot["id"] for _e, _s, shot in models.iter_shots(project))
    request = {
        "project_id": project["id"],
        "shot": {"id": shot_id},
        "lines": [{"text": "你好，世界", "speaker": "甲"}],
    }
    result = provider.execute(request)
    assert result["status"] == "done"
    assert result["artifact"]["path"].endswith(".mp3")
    assert service.store.resolve_asset(project["id"], result["artifact"]["path"]).is_file()

    bad = adapters.OpenAITTSProvider(service, {})
    with pytest.raises(ProviderError, match="base_url"):
        bad.execute(request)


def test_ffmpeg_provider_success_preview_and_failure(monkeypatch: pytest.MonkeyPatch, service: DramaService) -> None:
    project = _create_project(service)
    # Focus of this test is provider orchestration; media validation of the
    # composed temp file is covered in test_drama_compose_ffmpeg.py.
    monkeypatch.setattr(adapters, "_validate_compose_output", lambda _path: {"decoded": True})
    project_id = project["id"]

    def make_video_artifact(shot_id: str, simulated: bool) -> dict[str, Any]:
        rel = f"assets/shots/{shot_id}/scene.mp4"
        if not simulated:
            service.store.write_asset(project_id, rel, b"fake mp4 bytes")
        return {"kind": "video", "path": rel, "simulated": simulated}

    real_shot = next(shot for _e, _s, shot in models.iter_shots(service.get_project(project_id)))
    video_artifact = make_video_artifact(str(real_shot["id"]), simulated=False)
    project_doc: dict[str, Any] = {
        "id": project_id,
        "episodes": [
            {"scenes": [{"shots": [{"id": real_shot["id"], "stages": {"video": {"artifact": video_artifact}}}]}]}
        ],
    }

    runner_called: list[list[Path]] = []

    def runner(clips: list[Path], out_path: Path) -> None:
        runner_called.append(clips)
        out_path.write_bytes(b"final mp4")

    provider = adapters.FFmpegComposeProvider(service, runner=runner)
    result = provider.execute({"project": project_doc, "project_id": project_id})
    assert result["status"] == "done"
    assert result["simulated"] is False
    assert result["artifact"]["path"].endswith(".mp4")
    assert runner_called

    # 缺少真实视频 → 仅预览清单，不伪造 mp4。
    preview_artifact = make_video_artifact(str(real_shot["id"]), simulated=True)
    project_doc["episodes"][0]["scenes"][0]["shots"][0]["stages"]["video"] = {"artifact": preview_artifact}
    preview = provider.execute({"project": project_doc, "project_id": project_id})
    assert preview["status"] == "preview"
    assert preview["simulated"] is True
    assert preview["artifact"] is None

    def fail_runner(clips: list[Path], out_path: Path) -> None:
        raise RuntimeError("ffmpeg boom")

    failing = adapters.FFmpegComposeProvider(service, runner=fail_runner)
    project_doc["episodes"][0]["scenes"][0]["shots"][0]["stages"]["video"] = {
        "artifact": make_video_artifact(str(real_shot["id"]), simulated=False)
    }
    with pytest.raises(ProviderError, match="ffmpeg 合成失败"):
        failing.execute({"project": project_doc, "project_id": project_id})


# ------------------------------------------------- 11. checklist / srt content
def test_checklist_and_srt_include_dialogue_and_inner_monologue(service: DramaService) -> None:
    project = _create_project(service)
    checklist = service.export_checklist(project["id"])
    assert checklist["shots_total"] >= 1
    assert "episodes" in checklist

    srt_text = pipeline.build_srt(project)
    assert "：" in srt_text or "（心声）" in srt_text

    spoken = next(shot for _e, _s, shot in models.iter_shots(project) if shot.get("dialogue"))
    line_text = spoken["dialogue"][0]["text"]
    assert line_text in srt_text
    if spoken.get("inner_monologue"):
        assert "（心声）" in srt_text


# ---------------------------------------------------- 8. lifecycle / cancel
def test_startup_reconcile_marks_stale_tasks_failed(service: DramaService) -> None:
    project = _create_project(service)
    pid = project["id"]

    stale_running = models.new_task("continue", project_id=pid, idempotency_key="stale-1")
    stale_running["status"] = "running"
    stale_queued = models.new_task("continue", project_id=pid, idempotency_key="stale-2")
    stale_queued["status"] = "queued"
    service.store.save_task(stale_running)
    service.store.save_task(stale_queued)

    reconciled = service.pipeline.reconcile_stale_tasks()
    assert {t["id"] for t in reconciled} == {stale_running["id"], stale_queued["id"]}
    for brief in reconciled:
        task = service.get_task(brief["id"])
        assert task["status"] == "failed"
        assert "服务重启，任务已中断" in (task["error"] or "")


def test_cancel_task_semantics_are_idempotent(service: DramaService) -> None:
    project = _create_project(service)
    pid = project["id"]
    task = models.new_task("continue", project_id=pid, idempotency_key="cancel-1")
    task["status"] = "running"
    service.store.save_task(task)

    brief = service.cancel_task(task["id"])
    assert brief["status"] == "cancelled"

    # 重复取消幂等，不再抛冲突。
    again = service.cancel_task(task["id"])
    assert again["status"] == "cancelled"

    with pytest.raises(DramaNotFound):
        service.cancel_task("tsk_000000000000")


def test_cancel_terminal_task_is_rejected(service: DramaService) -> None:
    project = _create_project(service)
    done = service.continue_project(project["id"])
    with pytest.raises(DramaStateError):
        service.cancel_task(done["id"])


def test_idempotent_replay_does_not_reuse_orphan_task(service: DramaService) -> None:
    project = _create_project(service)
    pid = project["id"]
    orphan = models.new_task("continue", project_id=pid, idempotency_key="orphan-1")
    orphan["status"] = "running"
    service.store.save_task(orphan)

    replay = service.continue_project(pid, idempotency_key="orphan-1")
    # 孤儿任务不允许复用：新建一条任务，且不标记为幂等重放。
    assert replay["id"] != orphan["id"]
    assert not replay.get("idempotent_replay")
