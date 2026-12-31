"""Offline unit tests for video compose / media processing and compose pipeline flow.

Focus areas (mirrored in ``adapters.py`` and ``pipeline.py``):

* :class:`~local_ai_hub.drama.adapters.FFmpegComposeProvider` — orchestration of the
  real shot-video concat: input validation, placeholder preview branches, runner
  failure wrapping and final artifact write-out.
* :meth:`DramaPipeline._stage_compose` — checklist/subtitle generation, provider
  success / ``ProviderError`` / simulated-result handling and final export entry.
* Per-shot video / voice / upscale stage fallbacks and fail-closed guards.
* Cancel / idempotency bookkeeping around a running task.

Everything is isolated to ``tmp_path``: subprocess, ffmpeg/ffprobe, HTTP seams
and provider registries are replaced with in-process fakes; no network, real
media tool or user directory is touched.
"""

from __future__ import annotations

import base64
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub.drama import adapters, models, pipeline
from local_ai_hub.drama.providers import ProviderError
from local_ai_hub.drama.service import DramaService


# --------------------------------------------------------------------- helpers
def _make_registry_stub(provider: Any) -> Any:
    """Minimal provider registry returning the scripted provider for every kind."""

    class _StubRegistry:
        def resolve(self, kind: str, project: dict[str, Any] | None = None, *, stage: str | None = None) -> Any:
            return provider

    return _StubRegistry()


class _FakeComposeProvider:
    """Scripted compose provider recording the request it received."""

    kind = "compose"

    def __init__(self, result: dict[str, Any] | None = None, exc: BaseException | None = None) -> None:
        self._result = result
        self._exc = exc
        self.calls: list[dict[str, Any]] = []

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(request)
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


def _video_artifact(rel: str, *, simulated: bool, kind: str = "video") -> dict[str, Any]:
    return {"kind": kind, "path": rel, "simulated": simulated}


def _project_with_shot(
    project_id: str,
    shot_id: str,
    video_artifact: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stages: dict[str, Any] = {}
    if video_artifact is not None:
        stages["video"] = {"artifact": video_artifact}
    return {
        "id": project_id,
        "episodes": [{"id": "ep-1", "scenes": [{"id": "sc-1", "shots": [{"id": shot_id, "stages": stages}]}]}],
    }


def _store(tmp_path: Path) -> Any:
    from local_ai_hub.drama.store import DramaStore

    return DramaStore(tmp_path)


# ============================================================ FFmpeg provider
def test_ffmpeg_provider_id_and_preview_static() -> None:
    provider = adapters.FFmpegComposeProvider(None)
    assert provider.provider_id == "ffmpeg"
    preview = adapters.FFmpegComposeProvider._preview("清单预览")
    assert preview == {
        "status": "preview",
        "artifact": None,
        "simulated": True,
        "provider": "ffmpeg",
        "note": "清单预览",
    }


def test_ffmpeg_execute_rejects_non_dict_project(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    with pytest.raises(ProviderError, match="合成阶段缺少项目数据"):
        provider.execute({"project": ["not", "a", "dict"], "project_id": "prj_x"})


def test_ffmpeg_execute_preview_when_video_artifact_missing(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    project = _project_with_shot(models.new_id("prj"), "sh-1", {"artifact": None})
    result = provider.execute({"project": project})
    assert result["status"] == "preview"
    assert result["simulated"] is True
    assert result["artifact"] is None
    assert "尚缺真实镜头视频" in result["note"]


def test_ffmpeg_execute_preview_when_artifact_is_simulated(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    artifact = _video_artifact("assets/shots/sh-1/placeholder.mp4", simulated=True)
    project = _project_with_shot(models.new_id("prj"), "sh-1", artifact)
    result = provider.execute({"project": project})
    assert result["status"] == "preview"
    assert "尚缺真实镜头视频" in result["note"]


def test_ffmpeg_execute_preview_when_artifact_has_no_path(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    artifact = {"kind": "video", "simulated": False}
    project = _project_with_shot(models.new_id("prj"), "sh-1", artifact)
    result = provider.execute({"project": project})
    assert result["status"] == "preview"
    assert "尚缺真实镜头视频" in result["note"]


def test_ffmpeg_execute_preview_when_clip_file_missing(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    artifact = _video_artifact("assets/shots/sh-1/missing.mp4", simulated=False)
    project = _project_with_shot(models.new_id("prj"), "sh-1", artifact)
    result = provider.execute({"project": project})
    assert result["status"] == "preview"
    assert "存在缺失的镜头视频文件" in result["note"]


def test_ffmpeg_execute_preview_when_no_shots(tmp_path: Path) -> None:
    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=_store(tmp_path)))
    project = {"id": models.new_id("prj"), "episodes": []}
    result = provider.execute({"project": project})
    assert result["status"] == "preview"
    assert "没有可合成的镜头视频" in result["note"]


def test_ffmpeg_execute_success_concats_clips_and_writes_artifact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(adapters, "_validate_compose_output", lambda _path: {"decoded": True})
    store = _store(tmp_path)
    project_id = models.new_id("prj")
    clip1 = store.write_asset(project_id, "assets/shots/sh-1/clip1.mp4", b"clip-one")
    clip2 = store.write_asset(project_id, "assets/shots/sh-2/clip2.mp4", b"clip-two")
    artifact1 = _video_artifact(clip1, simulated=False)
    artifact2 = _video_artifact(clip2, simulated=False)
    project = {
        "id": project_id,
        "episodes": [
            {
                "id": "ep-1",
                "scenes": [
                    {"id": "sc-1", "shots": [{"id": "sh-1", "stages": {"video": {"artifact": artifact1}}}]},
                    {"id": "sc-2", "shots": [{"id": "sh-2", "stages": {"video": {"artifact": artifact2}}}]},
                ],
            }
        ],
    }

    runner_clips: list[list[Path]] = []

    def runner(clips: list[Path], out_path: Path) -> None:
        runner_clips.append(list(clips))
        out_path.write_bytes(b"final-mp4-bytes")

    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=store), runner=runner)
    result = provider.execute({"project": project, "project_id": project_id})

    assert result["status"] == "done"
    assert result["simulated"] is False
    assert result["provider"] == "ffmpeg"
    assert result["data"]["clips"] == 2
    artifact = result["artifact"]
    assert artifact["kind"] == "video"
    assert artifact["mime"] == "video/mp4"
    assert artifact["path"].endswith("_final.mp4")
    assert len(runner_clips) == 1
    assert len(runner_clips[0]) == 2
    assert store.resolve_asset(project_id, artifact["path"]).read_bytes() == b"final-mp4-bytes"


def test_ffmpeg_execute_wraps_runner_runtime_failure(tmp_path: Path) -> None:
    store = _store(tmp_path)
    project_id = models.new_id("prj")
    rel = store.write_asset(project_id, "assets/shots/sh-1/clip.mp4", b"clip")
    artifact = _video_artifact(rel, simulated=False)
    project = _project_with_shot(project_id, "sh-1", artifact)

    def failing_runner(clips: list[Path], out_path: Path) -> None:
        raise RuntimeError("runner boom")

    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=store), runner=failing_runner)
    with pytest.raises(ProviderError, match="ffmpeg 合成失败：runner boom") as exc:
        provider.execute({"project": project, "project_id": project_id})
    assert isinstance(exc.value.__cause__, RuntimeError)


def test_ffmpeg_execute_wraps_runner_provider_error(tmp_path: Path) -> None:
    store = _store(tmp_path)
    project_id = models.new_id("prj")
    rel = store.write_asset(project_id, "assets/shots/sh-1/clip.mp4", b"clip")
    artifact = _video_artifact(rel, simulated=False)
    project = _project_with_shot(project_id, "sh-1", artifact)

    def provider_error_runner(clips: list[Path], out_path: Path) -> None:
        raise ProviderError("ffmpeg 不可用")

    provider = adapters.FFmpegComposeProvider(SimpleNamespace(store=store), runner=provider_error_runner)
    with pytest.raises(ProviderError, match="ffmpeg 合成失败"):
        provider.execute({"project": project, "project_id": project_id})


# ============================================================ pipeline compose
@pytest.fixture
def service(tmp_path: Path) -> DramaService:
    return DramaService(data_dir=tmp_path)


def _new_project(service: DramaService) -> dict[str, Any]:
    created = service.create_project({"title": "合成测试", "genre": "urban", "logline": "合成流程覆盖"})
    return service.store.load_project(created["id"])


def test_stage_compose_real_artifact_appends_final_entry(service: DramaService) -> None:
    project = _new_project(service)
    final_artifact = {
        "kind": "video",
        "path": "exports/prj_x_final.mp4",
        "mime": "video/mp4",
        "simulated": False,
    }
    fake = _FakeComposeProvider(
        result={"status": "done", "artifact": final_artifact, "simulated": False, "provider": "ffmpeg", "note": "ok"}
    )
    service.providers.override("compose", fake)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-1")

    status, simulated, note = service.pipeline._stage_compose(project, task, force=True)

    assert status == "done"
    assert simulated is False
    assert "镜头就绪" in note
    exports = project["exports"]
    final_entries = [entry for entry in exports if entry["kind"] == "final_video"]
    assert len(final_entries) == 1
    entry = final_entries[0]
    assert entry["complete"] is True
    assert entry["simulated"] is False
    assert entry["artifact"]["project_id"] == project["id"]
    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request["task"] == "compose"
    assert request["project"] is project
    assert request["project_id"] == project["id"]


def test_stage_compose_provider_error_is_caught_and_logged(service: DramaService) -> None:
    project = _new_project(service)
    fake = _FakeComposeProvider(exc=ProviderError("合成器掉线了"))
    service.providers.override("compose", fake)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-err")

    status, simulated, note = service.pipeline._stage_compose(project, task, force=True)

    assert len(fake.calls) == 1
    logs = service.store.read_logs(project["id"], task_id=task["id"])
    assert any("成片合成失败：合成器掉线了" in str(item.get("message") or "") for item in logs)
    assert not [entry for entry in project["exports"] if entry["kind"] == "final_video"]
    assert status in {"preview", "done"}
    assert isinstance(simulated, bool)
    assert note


def test_stage_compose_simulated_result_is_ignored(service: DramaService) -> None:
    project = _new_project(service)
    artifact = {"kind": "video", "path": "exports/placeholder.mp4", "simulated": True}
    fake = _FakeComposeProvider(
        result={"status": "preview", "artifact": artifact, "simulated": True, "provider": "ffmpeg", "note": "占位"}
    )
    service.providers.override("compose", fake)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-sim")

    status, simulated, note = service.pipeline._stage_compose(project, task, force=True)

    assert not [entry for entry in project["exports"] if entry["kind"] == "final_video"]
    assert simulated is True
    assert "占位" in note or status == "preview"


def test_stage_compose_non_dict_artifact_is_ignored(service: DramaService) -> None:
    project = _new_project(service)
    fake = _FakeComposeProvider(result={"status": "done", "artifact": None, "simulated": False, "provider": "ffmpeg"})
    service.providers.override("compose", fake)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-noart")

    status, _simulated, _note = service.pipeline._stage_compose(project, task, force=True)
    assert not [entry for entry in project["exports"] if entry["kind"] == "final_video"]
    assert status in {"preview", "done"}


def test_stage_compose_non_dict_result_is_ignored(service: DramaService) -> None:
    class _OddProvider:
        kind = "compose"

        def execute(self, request: dict[str, Any]) -> str:
            return "not a dict"

    service.providers.override("compose", _OddProvider())
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-odd")

    status, _simulated, _note = service.pipeline._stage_compose(project, task, force=True)
    assert not [entry for entry in project["exports"] if entry["kind"] == "final_video"]
    assert status in {"preview", "done"}


def test_stage_compose_without_provider_writes_checklist_only(service: DramaService) -> None:
    project = _new_project(service)
    existing = [{"id": "exp-old", "kind": "checklist", "path": "exports/old.json"}]
    project["exports"] = list(existing)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-none")

    status, simulated, note = service.pipeline._stage_compose(project, task, force=True)

    checklist_entries = [entry for entry in project["exports"] if entry["path"] == "exports/checklist.json"]
    assert len(checklist_entries) == 1
    assert not [entry for entry in project["exports"] if entry["kind"] == "final_video"]
    assert service.store.resolve_asset(project["id"], "exports/checklist.json").is_file()
    assert status in {"preview", "done"}
    assert note


def test_stage_compose_preserves_prior_exports(service: DramaService) -> None:
    project = _new_project(service)
    project["exports"] = [{"id": "exp-prev", "kind": "final_video", "path": "exports/prev.mp4"}]
    fake = _FakeComposeProvider(
        result={
            "status": "done",
            "artifact": {"kind": "video", "path": "exports/prj_x_final.mp4", "mime": "video/mp4", "simulated": False},
            "simulated": False,
            "provider": "ffmpeg",
        }
    )
    service.providers.override("compose", fake)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-prev")

    service.pipeline._stage_compose(project, task, force=True)

    kinds = [entry["kind"] for entry in project["exports"]]
    assert kinds.count("final_video") == 2
    assert "checklist" in kinds


def test_episode_srt_unknown_episode_returns_empty(service: DramaService) -> None:
    project = _new_project(service)
    assert pipeline.DramaPipeline._episode_srt(project, "ep-does-not-exist") == ""


def test_stage_compose_episode_subtitle_is_written(service: DramaService) -> None:
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="compose-srt")
    service.pipeline._stage_compose(project, task, force=True)
    srt_files = list(service.store.project_dir(project["id"]).glob("exports/*subtitles.srt"))
    assert srt_files, "至少应生成一条字幕 SRT"


# ============================================================ per-shot stages
def _shot(shot_id: str = "sh-1", stages: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": shot_id, "title": "开场", "duration_sec": 4.0, "stages": stages or {}}


class _FakeVideoProvider:
    kind = "video"

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self._result = result or {
            "status": "done",
            "artifact": {"kind": "video", "path": "assets/shots/sh-1/real.mp4", "simulated": False},
            "simulated": False,
            "provider": "video:fake",
            "note": "真实出片",
            "data": {},
        }
        self.requests: list[dict[str, Any]] = []

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        return self._result


def test_shot_video_real_provider_result_passes_through(service: DramaService) -> None:
    project = _new_project(service)
    keyframe = {"artifact": {"kind": "image", "path": "assets/shots/sh-1/keyframe.png", "simulated": False}}
    shot = _shot(stages={"keyframe": keyframe})
    provider = _FakeVideoProvider()

    status, artifact, simulated, provider_name, note = service.pipeline._shot_video(project, shot, provider)

    assert status == "done"
    assert simulated is False
    assert provider_name == "video:fake"
    assert note == "真实出片"
    assert artifact is not None
    assert artifact["kind"] == "video"
    assert artifact["project_id"] == project["id"]
    assert provider.requests[0]["task"] == "video"


def test_shot_video_keeps_existing_video_prompt(service: DramaService) -> None:
    project = _new_project(service)
    keyframe = {"artifact": {"kind": "image", "path": "assets/shots/sh-1/keyframe.png", "simulated": False}}
    shot = _shot(stages={"keyframe": keyframe})
    shot["video_prompt"] = "沿用分镜里写好的视频提示词"
    provider = _FakeVideoProvider()

    service.pipeline._shot_video(project, shot, provider)

    assert shot["video_prompt"] == "沿用分镜里写好的视频提示词"
    assert provider.requests[0]["prompt"] == "沿用分镜里写好的视频提示词"


def test_shot_video_placeholder_when_keyframe_is_not_real(service: DramaService) -> None:
    project = _new_project(service)
    keyframe = {"artifact": {"kind": "svg", "path": "assets/shots/sh-1/keyframe.svg", "simulated": True}}
    shot = _shot(stages={"keyframe": keyframe})

    status, artifact, simulated, provider_name, note = service.pipeline._shot_video(project, shot, None)

    assert status == "preview"
    assert simulated is True
    assert provider_name == "placeholder"
    assert artifact is not None
    assert artifact["kind"] == "json"
    assert artifact["mime"] == "application/json"
    plan_path = artifact["path"]
    assert service.store.resolve_asset(project["id"], plan_path).is_file()
    assert "占位" in note


def test_shot_voice_skipped_when_no_lines(service: DramaService) -> None:
    project = _new_project(service)
    shot = _shot()
    status, artifact, simulated, provider_name, note = service.pipeline._shot_voice(project, shot, _FakeVideoProvider())
    assert status == "skipped"
    assert artifact is None
    assert simulated is False
    assert note == "本镜头无对白与心理活动"


def test_shot_voice_real_provider_passes_through(service: DramaService) -> None:
    project = _new_project(service)
    shot = _shot()
    shot["dialogue"] = [{"text": "你好", "speaker": "甲"}]
    provider = _FakeVideoProvider(
        result={
            "status": "done",
            "artifact": {"kind": "audio", "path": "assets/shots/sh-1/voice.mp3", "simulated": False},
            "simulated": False,
            "provider": "tts:fake",
            "note": "配音完成",
            "data": {},
        }
    )
    status, artifact, simulated, provider_name, note = service.pipeline._shot_voice(project, shot, provider)
    assert status == "done"
    assert simulated is False
    assert provider_name == "tts:fake"
    assert artifact is not None and artifact["kind"] == "audio"
    assert provider.requests[0]["lines"]


def test_shot_upscale_skipped_when_disabled(service: DramaService) -> None:
    project = _new_project(service)
    shot = _shot()
    shot["upscale"] = {"enabled": False}
    status, artifact, simulated, provider_name, note = service.pipeline._shot_upscale(
        project, shot, _FakeVideoProvider()
    )
    assert status == "skipped"
    assert artifact is None
    assert note == "该镜头已关闭超分"


def test_shot_upscale_placeholder_when_no_real_video(service: DramaService) -> None:
    project = _new_project(service)
    video_state = {"artifact": {"kind": "json", "path": "assets/shots/sh-1/video_plan.json", "simulated": True}}
    shot = _shot(stages={"video": video_state})
    status, artifact, simulated, provider_name, note = service.pipeline._shot_upscale(project, shot, None)
    assert status == "preview"
    assert simulated is True
    assert artifact is not None and artifact["kind"] == "json"
    assert service.store.resolve_asset(project["id"], artifact["path"]).is_file()
    assert "超分" in note


def test_shot_upscale_real_provider_passes_through(service: DramaService) -> None:
    project = _new_project(service)
    video_state = {"artifact": {"kind": "video", "path": "assets/shots/sh-1/real.mp4", "simulated": False}}
    shot = _shot(stages={"video": video_state})
    provider = _FakeVideoProvider(
        result={
            "status": "done",
            "artifact": {"kind": "video", "path": "assets/shots/sh-1/upscaled.mp4", "simulated": False},
            "simulated": False,
            "provider": "upscale:fake",
            "note": "超分完成",
            "data": {},
        }
    )
    status, artifact, simulated, provider_name, note = service.pipeline._shot_upscale(project, shot, provider)
    assert status == "done"
    assert simulated is False
    assert provider_name == "upscale:fake"
    assert artifact is not None and artifact["kind"] == "video"
    assert provider.requests[0]["source"] == "assets/shots/sh-1/real.mp4"


# ============================================================ cancel / idempotency
def test_execute_aborts_when_cancel_event_already_set(service: DramaService) -> None:
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="cancel-exec")
    task["progress"] = {"total": 1, "done": 0}
    event = threading.Event()
    event.set()
    service.pipeline._cancel_events[task["id"]] = event

    service.pipeline._execute(project, task, ["compose"], force=True, kind="continue", shot_id=None)

    assert task["status"] == "cancelled"
    assert task["error"] == "已取消"
    assert task["finished_at"]
    assert task["progress"]["current_stage"] is None


def test_find_existing_reuses_terminal_task(service: DramaService) -> None:
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="idem-term")
    task["status"] = "succeeded"
    service.store.save_task(task)

    found = service.pipeline._find_existing(project["id"], "idem-term")
    assert found is not None and found["id"] == task["id"]


def test_find_existing_reuses_running_task_owned_by_process(service: DramaService) -> None:
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="idem-running")
    task["status"] = "running"
    service.store.save_task(task)
    service.pipeline._cancel_events[task["id"]] = threading.Event()

    found = service.pipeline._find_existing(project["id"], "idem-running")
    assert found is not None and found["id"] == task["id"]


def test_find_existing_skips_orphan_running_task(service: DramaService) -> None:
    project = _new_project(service)
    orphan = models.new_task("continue", project_id=project["id"], idempotency_key="idem-orphan")
    orphan["status"] = "running"
    service.store.save_task(orphan)

    found = service.pipeline._find_existing(project["id"], "idem-orphan")
    assert found is None


def test_find_existing_returns_none_without_key(service: DramaService) -> None:
    project = _new_project(service)
    assert service.pipeline._find_existing(project["id"], None) is None
    assert service.pipeline._find_existing(project["id"], "") is None


def test_cancel_task_marks_cancelled_and_is_idempotent(service: DramaService) -> None:
    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="cancel-task")
    task["status"] = "running"
    service.store.save_task(task)

    first = service.cancel_task(task["id"])
    assert first["status"] == "cancelled"
    again = service.cancel_task(task["id"])
    assert again["status"] == "cancelled"
    assert service.pipeline._cancel_events.get(task["id"]) is None


def test_cancel_task_rejects_terminal(service: DramaService) -> None:
    from local_ai_hub.drama.models import DramaStateError

    project = _new_project(service)
    task = models.new_task("continue", project_id=project["id"], idempotency_key="cancel-term")
    task["status"] = "failed"
    service.store.save_task(task)

    with pytest.raises(DramaStateError, match="任务已结束"):
        service.cancel_task(task["id"])


# ============================================================ TTS adapter
def _plain_service(tmp_path: Path) -> Any:
    return SimpleNamespace(store=_store(tmp_path))


def test_tts_skipped_when_no_lines(tmp_path: Path) -> None:
    provider = adapters.OpenAITTSProvider(_plain_service(tmp_path), {"base_url": "http://tts.local/v1"})
    result = provider.execute({"lines": [], "project_id": models.new_id("prj")})
    assert result["status"] == "skipped"
    assert result["artifact"] is None
    assert result["note"] == "无对白行"


def test_tts_skipped_when_all_lines_empty(tmp_path: Path) -> None:
    provider = adapters.OpenAITTSProvider(_plain_service(tmp_path), {"base_url": "http://tts.local/v1"})
    result = provider.execute({"lines": [{"text": "   "}, {"text": ""}], "project_id": models.new_id("prj")})
    assert result["status"] == "skipped"
    assert result["artifact"] is None
    assert "没有可合成的语音行" in result["note"]


def test_tts_missing_base_url_raises(tmp_path: Path) -> None:
    provider = adapters.OpenAITTSProvider(_plain_service(tmp_path), {})
    with pytest.raises(ProviderError, match="base_url"):
        provider.execute({"lines": [{"text": "hi"}], "project_id": models.new_id("prj")})


def test_tts_post_failure_is_wrapped(tmp_path: Path) -> None:
    def boom(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("net down")

    provider = adapters.OpenAITTSProvider(_plain_service(tmp_path), {"base_url": "http://tts.local"}, post_bytes=boom)
    with pytest.raises(ProviderError, match="TTS 合成失败：net down") as exc:
        provider.execute({"lines": [{"text": "hi"}], "project_id": models.new_id("prj")})
    assert isinstance(exc.value.__cause__, RuntimeError)


def test_tts_success_writes_opus_line(tmp_path: Path) -> None:
    pid = models.new_id("prj")
    provider = adapters.OpenAITTSProvider(
        _plain_service(tmp_path),
        {"base_url": "http://tts.local", "model": "voice-1", "response_format": "opus"},
        post_bytes=lambda *a, **k: b"\x00opus-bytes",
    )
    result = provider.execute({"lines": [{"text": "你好，世界", "speaker": "甲"}], "project_id": pid})
    assert result["status"] == "done"
    artifact = result["artifact"]
    assert artifact["path"].endswith(".opus")
    assert artifact["mime"] == "audio/opus"
    assert _store(tmp_path).resolve_asset(pid, artifact["path"]).read_bytes() == b"\x00opus-bytes"


def test_tts_provider_id_local_and_cloud(tmp_path: Path) -> None:
    local = adapters.OpenAITTSProvider(_plain_service(tmp_path), {"name": "narrator"})
    assert local.provider_id == "tts:narrator"
    cloud = adapters.OpenAITTSProvider(_plain_service(tmp_path), {"id": "ep-1", "name": "narrator"}, cloud=True)
    assert cloud.provider_id == "cloud-tts:ep-1"


# ============================================================ Image adapter
def _png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"x" * 20


def test_image_missing_address_model_prompt(tmp_path: Path) -> None:
    ns = _plain_service(tmp_path)
    with pytest.raises(ProviderError, match="服务地址"):
        adapters.OpenAIImageProvider(ns, {"id": "e"}).execute({"prompt": "雨"})
    with pytest.raises(ProviderError, match="模型名"):
        adapters.OpenAIImageProvider(ns, {"id": "e", "base_url": "http://x.local"}).execute({"prompt": "雨"})
    with pytest.raises(ProviderError, match="提示词"):
        adapters.OpenAIImageProvider(ns, {"id": "e", "base_url": "http://x.local", "model": "m"}).execute(
            {"prompt": ""}
        )


def test_image_post_failure_is_wrapped(tmp_path: Path) -> None:
    ns = _plain_service(tmp_path)

    def fail(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("down")

    provider = adapters.OpenAIImageProvider(ns, {"id": "e", "base_url": "http://x.local", "model": "m"}, post_json=fail)
    with pytest.raises(ProviderError, match="云端图像模型调用失败"):
        provider.execute({"prompt": "雨"})


def test_image_empty_data_list_raises(tmp_path: Path) -> None:
    ns = _plain_service(tmp_path)
    provider = adapters.OpenAIImageProvider(
        ns,
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": []},
    )
    with pytest.raises(ProviderError, match="未返回可用图片"):
        provider.execute({"prompt": "雨"})


def test_image_b64_success_writes_asset(tmp_path: Path) -> None:
    pid = models.new_id("prj")
    b64 = base64.b64encode(_png_bytes()).decode()
    provider = adapters.OpenAIImageProvider(
        _plain_service(tmp_path),
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": [{"b64_json": b64}]},
    )
    result = provider.execute({"project_id": pid, "shot": {"id": "sh-1"}, "prompt": "雨夜"})
    assert result["status"] == "done"
    artifact = result["artifact"]
    assert artifact["path"].endswith(".png")
    assert artifact["mime"] == "image/png"
    assert _store(tmp_path).resolve_asset(pid, artifact["path"]).is_file()


def test_image_b64_data_url_prefix_is_stripped(tmp_path: Path) -> None:
    pid = models.new_id("prj")
    b64 = base64.b64encode(_png_bytes()).decode()
    provider = adapters.OpenAIImageProvider(
        _plain_service(tmp_path),
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": [{"b64_json": f"data:image/png;base64,{b64}"}]},
    )
    result = provider.execute({"project_id": pid, "shot": {"id": "sh-1"}, "prompt": "雨"})
    assert result["artifact"]["path"].endswith(".png")


def test_image_b64_decode_error_raises(tmp_path: Path) -> None:
    provider = adapters.OpenAIImageProvider(
        _plain_service(tmp_path),
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": [{"b64_json": "!!!not-base64!!!="}]},
    )
    with pytest.raises(ProviderError, match="base64"):
        provider.execute({"prompt": "雨"})


def test_image_non_public_url_rejected(tmp_path: Path) -> None:
    provider = adapters.OpenAIImageProvider(
        _plain_service(tmp_path),
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": [{"url": "http://127.0.0.1/a.png"}]},
    )
    with pytest.raises(ProviderError, match="公网"):
        provider.execute({"prompt": "雨"})


def test_image_url_download_success(tmp_path: Path) -> None:
    pid = models.new_id("prj")
    provider = adapters.OpenAIImageProvider(
        _plain_service(tmp_path),
        {"id": "e", "base_url": "http://x.local", "model": "m"},
        post_json=lambda *a, **k: {"data": [{"url": "http://example.com/a.webp"}]},
        get_bytes=lambda *a, **k: _png_bytes(),
    )
    result = provider.execute({"project_id": pid, "shot": {"id": "sh-1"}, "prompt": "雨"})
    assert result["artifact"]["path"].endswith(".webp")


def test_image_mime_helpers() -> None:
    jpeg = b"\xff\xd8\xff" + b"j" * 10
    webp = b"RIFF" + b"0" * 4 + b"WEBP" + b"w" * 10
    assert adapters._image_mime_from_bytes(jpeg) == "image/jpeg"
    assert adapters._image_mime_from_bytes(webp) == "image/webp"
    assert adapters._image_mime_from_bytes(b"unknown") == "image/png"
    assert adapters._image_mime_from_url("http://example.com/a.JPG?x=1") == "image/jpeg"
    assert adapters._image_mime_from_url("http://example.com/a.webp") == "image/webp"
    assert adapters._image_mime_from_url("http://example.com/a.bin") == "image/png"
    assert adapters.OpenAIImageProvider._rel_with_mime("assets/x", "image/jpeg") == "assets/x.jpg"
    assert adapters.OpenAIImageProvider._rel_with_mime("assets/x.png", "image/png") == "assets/x.png"


# ============================================================ ComfyUI adapter
def _comfy_provider(
    ns: Any,
    *,
    endpoint: str | None = None,
    post_json: Any = None,
    get_json: Any = None,
    get_bytes: Any = None,
    upload: Any = None,
    kind: str | None = None,
) -> adapters.ComfyUIWorkflowProvider:
    return adapters.ComfyUIWorkflowProvider(
        ns,
        {"id": "p1", "stage": "keyframe"},
        kind=kind,
        post_json=post_json,
        get_json=get_json,
        get_bytes=get_bytes,
        upload=upload,
        endpoint=endpoint,
    )


def test_comfy_no_graph_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({}, {"errors": ["缺工作流"]}),
    )
    p = _comfy_provider(_plain_service(tmp_path), endpoint="http://127.0.0.1:8188")
    with pytest.raises(ProviderError, match="缺工作流"):
        p.execute({})


def test_comfy_missing_endpoint_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({"1": {"inputs": {}}}, {"errors": []}),
    )
    p = _comfy_provider(_plain_service(tmp_path))
    with pytest.raises(ProviderError, match="未检测到运行中的 ComfyUI"):
        p.execute({})


def test_comfy_rejects_submission_without_prompt_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({"1": {"inputs": {}}}, {"errors": []}),
    )
    p = _comfy_provider(
        _plain_service(tmp_path),
        endpoint="http://127.0.0.1:8188",
        post_json=lambda *a, **k: {"node_errors": "bad"},
    )
    with pytest.raises(ProviderError, match="ComfyUI 拒绝了工作流"):
        p.execute({})


def test_comfy_timeout_waits_then_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({"1": {"inputs": {}}}, {"errors": []}),
    )
    p = _comfy_provider(
        _plain_service(tmp_path),
        endpoint="http://127.0.0.1:8188",
        post_json=lambda *a, **k: {"prompt_id": "pid-1"},
        get_json=lambda *a, **k: {},
    )
    p._timeout = 0.05
    p._poll = 0.01
    with pytest.raises(ProviderError, match="等待 ComfyUI 产出超时"):
        p.execute({})


def test_comfy_no_output_files_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({"1": {"inputs": {}}}, {"errors": []}),
    )
    pid = models.new_id("prj")
    p = _comfy_provider(
        _plain_service(tmp_path),
        endpoint="http://127.0.0.1:8188",
        post_json=lambda *a, **k: {"prompt_id": "pid-1"},
        get_json=lambda *a, **k: {"pid-1": {"outputs": {"5": {"images": []}}}},
    )
    with pytest.raises(ProviderError, match="未产出可用文件"):
        p.execute({"project_id": pid})


def test_comfy_video_kind_rejects_png_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.workflow_graph,
        "resolve_pack_graph",
        lambda pack, root, models_dir=None: ({"1": {"inputs": {}}}, {"errors": []}),
    )
    pid = models.new_id("prj")
    p = _comfy_provider(
        _plain_service(tmp_path),
        endpoint="http://127.0.0.1:8188",
        kind="video",
        post_json=lambda *a, **k: {"prompt_id": "pid-1"},
        get_json=lambda *a, **k: {"pid-1": {"outputs": {"5": {"images": [{"filename": "out.png"}]}}}},
        get_bytes=lambda *a, **k: _png_bytes(),
    )
    with pytest.raises(ProviderError, match="未产出真实视频"):
        p.execute({"project_id": pid, "shot": {"id": "sh-1"}})


def test_comfy_download_skips_non_dict_entries(tmp_path: Path) -> None:
    ns = _plain_service(tmp_path)
    p = _comfy_provider(ns, endpoint="http://127.0.0.1:8188")
    outputs = {"bad": "not-a-dict", "node": {"images": [123, {"filename": ""}]}}
    files = p._download_outputs("http://127.0.0.1:8188", outputs, {"project_id": models.new_id("prj")})
    assert files == []


def test_comfy_download_failure_is_wrapped(tmp_path: Path) -> None:
    def boom(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("download boom")

    p = _comfy_provider(_plain_service(tmp_path), endpoint="http://127.0.0.1:8188", get_bytes=boom)
    outputs = {"5": {"images": [{"filename": "out.png"}]}}
    with pytest.raises(ProviderError, match="下载 ComfyUI 输出失败"):
        p._download_outputs("http://127.0.0.1:8188", outputs, {"project_id": models.new_id("prj")})


def test_comfy_upload_image_missing_file_returns_none(tmp_path: Path) -> None:
    p = _comfy_provider(_plain_service(tmp_path))
    result = p._upload_image("http://127.0.0.1:8188", {"project_id": models.new_id("prj")}, "assets/missing.png")
    assert result is None


def test_comfy_model_placeholders_left_when_no_checkpoints(tmp_path: Path) -> None:
    p = _comfy_provider(_plain_service(tmp_path))
    graph = {"1": {"inputs": {"ckpt": "__CHECKPOINT__"}}}
    p._fill_model_placeholders(graph)
    assert graph["1"]["inputs"]["ckpt"] == "__CHECKPOINT__"


# ============================================================ Tela video adapter
def _tela_registry(tmp_path: Path) -> Any:
    return SimpleNamespace(store=_store(tmp_path))


def test_tela_unavailable_info_and_execute(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.h3_tela,
        "probe_tela_recipe",
        lambda _root: {"available": False, "missing": ["tela 0.6.1"], "recipe": {}},
    )
    provider = adapters.TelaH3Provider(_tela_registry(tmp_path))
    info = provider.info()
    assert info["available"] is False
    assert info["simulated"] is True
    with pytest.raises(ProviderError, match="tela H3 NVFP4 不可用"):
        provider.execute({"project_id": models.new_id("prj"), "shot": {"id": "sh-1"}})


def test_tela_guards_missing_image_placeholder_svg_missing_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        adapters.h3_tela,
        "probe_tela_recipe",
        lambda _root: {
            "available": True,
            "exe": "tela.exe",
            "checkpoint": "c.safetensors",
            "models_dir": "m",
            "recipe": {},
        },
    )
    pid = models.new_id("prj")
    provider = adapters.TelaH3Provider(_tela_registry(tmp_path))
    shot = {"id": "sh-1"}

    with pytest.raises(ProviderError, match="缺少镜头关键帧"):
        provider.execute({"project_id": pid, "shot": shot, "prompt": "雨"})

    svg_shot = {"id": "sh-1", "stages": {"keyframe": {"artifact": {"simulated": True, "kind": "svg"}}}}
    with pytest.raises(ProviderError, match="占位 SVG"):
        provider.execute({"project_id": pid, "shot": svg_shot, "prompt": "雨", "image": "assets/k.svg"})

    with pytest.raises(ProviderError, match="文件不存在"):
        provider.execute({"project_id": pid, "shot": shot, "prompt": "雨", "image": "assets/k.png"})

    store = _store(tmp_path)
    rel = store.write_asset(pid, "assets/k.png", _png_bytes())
    with pytest.raises(ProviderError, match="视频提示词为空"):
        provider.execute({"project_id": pid, "shot": shot, "image": rel, "prompt": "  "})


def test_tela_success_with_bad_seed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.h3_tela,
        "probe_tela_recipe",
        lambda _root: {
            "available": True,
            "exe": "tela.exe",
            "checkpoint": "c.safetensors",
            "models_dir": "m",
            "recipe": {},
        },
    )
    rendered: list[dict[str, Any]] = []

    def fake_render(**kwargs: Any) -> dict[str, Any]:
        rendered.append(kwargs)
        Path(kwargs["output_path"]).write_bytes(b"\x00video")
        return {"seconds": 3.2, "size": 1234, "recipe": {"fps": 24}}

    monkeypatch.setattr(adapters.h3_tela, "run_tela_render", fake_render)
    pid = models.new_id("prj")
    store = _store(tmp_path)
    rel = store.write_asset(pid, "assets/k.png", _png_bytes())
    provider = adapters.TelaH3Provider(SimpleNamespace(store=store))

    result = provider.execute(
        {"project_id": pid, "shot": {"id": "sh-1"}, "image": rel, "prompt": "雨景", "seed": "not-an-int"}
    )
    assert result["status"] == "done"
    assert result["artifact"]["kind"] == "video"
    assert result["artifact"]["mime"] == "video/mp4"
    assert rendered[0]["seed"] == 20261216
    assert store.resolve_asset(pid, result["artifact"]["path"]).is_file()


# ============================================================ pipeline failure isolation
class _BoomProvider:
    """Provider that always raises a generic (non-ProviderError) failure."""

    kind = "video"

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        raise self._exc


def test_execute_shot_stage_records_provider_failure(service: DramaService) -> None:
    project = _new_project(service)
    shots = [shot for _e, _s, shot in models.iter_shots(project)]
    for shot in shots:
        shot.setdefault("stages", {})["keyframe"] = {
            "artifact": {"kind": "image", "path": f"assets/shots/{shot['id']}/key.png", "simulated": False}
        }
    service.providers.override("video", _BoomProvider(RuntimeError("镜头渲染 boom")))
    task = models.new_task("continue", project_id=project["id"])
    task["progress"]["total"] = len(shots)

    service.pipeline._execute_shot_stage(project, task, "video", shots, force=True)

    for shot in shots:
        state = (shot.get("stages") or {}).get("video") or {}
        assert state["status"] == "failed"
        assert "镜头渲染 boom" in str(state.get("error") or "")
    assert task["stage_results"]["video"]["failed"] == len(shots)
    logs = service.store.read_logs(project["id"], task_id=task["id"])
    assert any("失败" in str(item.get("message") or "") for item in logs)


def test_execute_project_stage_records_compose_failure(service: DramaService) -> None:
    project = _new_project(service)
    service.providers.override("compose", _BoomProvider(RuntimeError("成片合成 boom")))
    task = models.new_task("continue", project_id=project["id"])

    service.pipeline._execute_project_stage(project, task, "compose", force=True, kind="continue")

    compose_state = project["pipeline"]["compose"]
    assert compose_state["status"] == "failed"
    assert "成片合成 boom" in str(compose_state.get("error") or "")
    assert task["stage_results"]["compose"]["failed"] == 1


def test_tts_aac_uses_m4a_container(tmp_path: Path) -> None:
    pid = models.new_id("prj")
    provider = adapters.OpenAITTSProvider(
        _plain_service(tmp_path),
        {"base_url": "http://tts.local", "model": "v", "response_format": "aac"},
        post_bytes=lambda *a, **k: b"\x00aac",
    )
    result = provider.execute({"lines": [{"text": "独白"}], "project_id": pid})
    assert result["status"] == "done"
    assert result["artifact"]["path"].endswith(".m4a")
    assert result["artifact"]["mime"] == "audio/mp4"


def test_tts_default_provider_id_is_openai(tmp_path: Path) -> None:
    provider = adapters.OpenAITTSProvider(_plain_service(tmp_path), {})
    assert provider.provider_id == "tts:openai"


def test_comfy_endpoint_and_status_fallbacks(tmp_path: Path) -> None:
    custom = _comfy_provider(_plain_service(tmp_path), endpoint="http://127.0.0.1:8188")
    assert custom._comfy_endpoint() == "http://127.0.0.1:8188"
    default = _comfy_provider(_plain_service(tmp_path))
    assert default._comfy_endpoint() == ""
    assert default._comfy_status() == {}


def test_tela_info_available_when_probe_ready(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        adapters.h3_tela,
        "probe_tela_recipe",
        lambda _root: {"available": True, "missing": [], "recipe": {"fps": 24}},
    )
    provider = adapters.TelaH3Provider(_tela_registry(tmp_path))
    info = provider.info()
    assert info["available"] is True
    assert info["simulated"] is False
    assert info["provider"] == "tela:h3-nvfp4"


def test_image_rel_replaces_existing_suffix() -> None:
    assert adapters.OpenAIImageProvider._rel_with_mime("assets/a.png", "image/webp") == "assets/a.webp"
    assert adapters.OpenAIImageProvider._rel_with_mime("assets/a", "image/webp") == "assets/a.webp"
