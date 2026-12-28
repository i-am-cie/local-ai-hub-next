"""v0.26.4 regression tests: Qwen-Image 2.1 workbench support, 3D classification.

Reporter screenshot: the simple workbench 画图 page showed
``direct3d_v3_1.1_1024_int8_convrot`` as "需先准备" even though a complete
Qwen-Image 2.1 stack was installed under ComfyUI ``diffusion_models`` +
``text_encoders`` + ``vae``.  Root causes pinned here:

* ``support()`` only accepted ``metadata.checkpoint_name`` so every
  ``diffusion_models``/``unet`` image model was rejected and ``_run_image``
  always loaded the checkpoint template.
* ``classify_comfy_folder("diffusion_models", ...)`` fell back to ``image``
  for Direct3D / Pixal3D / SDForcer (all 3D generation models), so they were
  listed as image models ahead of the real Qwen model.
* The simple-mode advice always said "画图环境没准备好" even when the real
  problem was a missing workflow template or missing companion weights.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from local_ai_hub import model_dir_catalog as catalog  # noqa: E402
from local_ai_hub.comfy_stacks import (  # noqa: E402
    build_qwen_image_graph,
    find_qwen_image_stack,
    inspect_qwen_image_stack,
    pick_qwen_image_weights,
)
from local_ai_hub.desktop.pages.simple import (  # noqa: E402
    simple_model_advice,
    simple_model_kind,
)
from local_ai_hub.desktop.pages.workbench import WorkbenchPage  # noqa: E402
from local_ai_hub.drama import workflow_graph  # noqa: E402
from local_ai_hub.lifecycle.config import AppPaths  # noqa: E402
from local_ai_hub.lifecycle.core.catalog import ModelCatalog  # noqa: E402
from local_ai_hub.lifecycle.core.store import ModelStore  # noqa: E402
from local_ai_hub.lifecycle.services import workbench as wb_mod  # noqa: E402
from local_ai_hub.lifecycle.services.settings_service import SettingsService  # noqa: E402
from local_ai_hub.lifecycle.services.workbench import (  # noqa: E402
    WorkbenchCancelled,
    WorkbenchError,
    WorkbenchService,
)

ROOT = Path(__file__).resolve().parents[1]
BIG = 17 * 1024 * 1024


def _big_file(path: Path) -> None:
    """Create a >16MB sparse weight placeholder without writing 17MB of data."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(BIG)


def _make_models_dir(tmp_path: Path, *, with_clip: bool = True, with_vae: bool = True) -> tuple[Path, Path]:
    comfy_root = tmp_path / "ComfyUI"
    models = comfy_root / "models"
    _big_file(models / "diffusion_models" / "qwen_image_2.1_int8_convrot.safetensors")
    _big_file(models / "diffusion_models" / "qwen-image-edit-2511-Q4_K_M.gguf")
    _big_file(models / "diffusion_models" / "direct3d_v3_1.1_1024_int8_convrot.safetensors")
    _big_file(models / "diffusion_models" / "pixal3d_int8_convrot.safetensors")
    _big_file(models / "diffusion_models" / "sdforcer_int8_convrot.safetensors")
    if with_clip:
        _big_file(models / "text_encoders" / "qwen3vl_8b_int8_convrot.safetensors")
        _big_file(models / "text_encoders" / "qwen3.5_9b_qwen_image_2.1_pe_i2i.int8_convrot.safetensors")
        _big_file(models / "text_encoders" / "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors")
    if with_vae:
        _big_file(models / "vae" / "qwen_image_2.1_vae_bf16.safetensors")
        _big_file(models / "vae" / "qwen_image_vae.safetensors")
    return comfy_root, models


def _comfy_record(
    uid: str,
    name: str,
    filename: str,
    *,
    comfy_root: Path,
    stored_category: str = "image",
    folder: str = "diffusion_models",
) -> dict[str, Any]:
    return {
        "uid": uid,
        "model_id": filename,
        "name": name,
        "category": stored_category,
        "source": "discovered",
        "runtime": "comfyui",
        "runtime_model": filename,
        "status": "running",
        "endpoint": "http://127.0.0.1:8188",
        "port": 8188,
        "install_path": str(comfy_root / "models" / folder / filename),
        "metadata": {
            "scanner": "comfyui",
            "comfyui_root": str(comfy_root),
            "folder": folder,
            "checkpoint_name": None,
            "needs_workflow_template": True,
        },
    }


def _service(tmp_path: Path) -> tuple[WorkbenchService, ModelStore]:
    paths = AppPaths.resolve(root=ROOT, data_dir=tmp_path / "data")
    paths.ensure_runtime_dirs()
    store = ModelStore(paths.db_path)
    service = WorkbenchService(paths, store, SettingsService(paths.settings_file), ModelCatalog(paths.catalog_file))
    return service, store


# ------------------------------------------------------------------ classifiers
def test_3d_models_are_no_longer_classified_as_image() -> None:
    for name in (
        "direct3d_v3_1.1_1024_int8_convrot.safetensors",
        "direct3d_v3_1.1_512_int8_convrot.safetensors",
        "pixal3d_int8_convrot.safetensors",
        "sdforcer_int8_convrot.safetensors",
        "trellis_2_int8_convrot.safetensors",
    ):
        assert catalog.classify_path(name) == "3d", name
        assert catalog.classify_comfy_folder("diffusion_models", name) == "3d", name
        assert catalog.classify_comfy_folder("unet", name) == "3d", name
    # Real image models stay image; known video / upscale / component folders unchanged.
    assert catalog.classify_comfy_folder("diffusion_models", "qwen_image_2.1_int8_convrot.safetensors") == "image"
    assert catalog.classify_comfy_folder("diffusion_models", "qwen-image-edit-2511-Q4_K_M.gguf") == "image"
    assert (
        catalog.classify_comfy_folder("diffusion_models", "minimax_h3_ref2va_pruned_int8_convrot.safetensors")
        == "video"
    )
    assert catalog.classify_comfy_folder("diffusion_models", "seedvr2_7b_int8_convrot.safetensors") == "upscale"
    assert catalog.classify_comfy_folder("loras", "qwen-image-2.1-consistency.safetensors") == "component"
    assert catalog.classify_comfy_folder("vae", "qwen_image_2.1_vae_bf16.safetensors") == "component"


# ------------------------------------------------------------------ stack helper
def test_inspect_qwen_image_stack_picks_t2i_weights(tmp_path: Path) -> None:
    _comfy_root, models = _make_models_dir(tmp_path)
    info = inspect_qwen_image_stack(models)
    assert info["ready"] is True and info["missing"] == []
    assert info["unet"] == "qwen_image_2.1_int8_convrot.safetensors"
    assert info["clip"] == "qwen3vl_8b_int8_convrot.safetensors"
    assert info["vae"] == "qwen_image_2.1_vae_bf16.safetensors"
    assert find_qwen_image_stack(models) == {"unet": info["unet"], "clip": info["clip"], "vae": info["vae"]}
    # Missing clip / vae are reported precisely.
    only_unet = tmp_path / "partial" / "models"
    _big_file(only_unet / "diffusion_models" / "qwen_image_2.1_int8_convrot.safetensors")
    partial = inspect_qwen_image_stack(only_unet)
    assert partial["ready"] is False
    assert partial["missing"] == ["clip", "vae"]
    assert find_qwen_image_stack(only_unet) is None


def test_pick_qwen_weights_ignores_edit_gguf_and_non_qwen(tmp_path: Path) -> None:
    picked = pick_qwen_image_weights(
        ["qwen-image-edit-2511-Q4_K_M.gguf", "qwen_image_2.1_int8_convrot.safetensors", "minimax_h3.safetensors"],
        ["minimax_h3_clip.safetensors", "qwen3vl_8b_int8_convrot.safetensors", "qwen_2.5_vl_7b.safetensors"],
        ["seedvr2_vae.safetensors", "qwen_image_vae.safetensors", "qwen_image_2.1_vae_bf16.safetensors"],
    )
    assert picked == {
        "unet": "qwen_image_2.1_int8_convrot.safetensors",
        "clip": "qwen3vl_8b_int8_convrot.safetensors",
        "vae": "qwen_image_2.1_vae_bf16.safetensors",
    }


# ------------------------------------------------------------------ list/support
def test_workbench_lists_qwen_supported_and_reclassifies_3d(tmp_path: Path) -> None:
    comfy_root, _models = _make_models_dir(tmp_path)
    service, store = _service(tmp_path)
    try:
        for uid, name, filename, stored in (
            ("c:qwen", "qwen_image_2.1_int8_convrot", "qwen_image_2.1_int8_convrot.safetensors", "image"),
            ("c:edit", "qwen-image-edit-2511-Q4_K_M", "qwen-image-edit-2511-Q4_K_M.gguf", "image"),
            ("c:d3", "direct3d_v3_1.1_1024_int8_convrot", "direct3d_v3_1.1_1024_int8_convrot.safetensors", "image"),
            ("c:p3", "pixal3d_int8_convrot", "pixal3d_int8_convrot.safetensors", "image"),
            ("c:sdf", "sdforcer_int8_convrot", "sdforcer_int8_convrot.safetensors", "image"),
        ):
            store.upsert_model(_comfy_record(uid, name, filename, comfy_root=comfy_root, stored_category=stored))
        items = {item["uid"]: item for item in service.list_models()}

        qwen = items["c:qwen"]
        assert qwen["supported"] is True and qwen["workbench_type"] == "image" and qwen["reason"] is None
        assert qwen["category"] == "image"
        assert qwen["defaults"]["steps"] == 30 and qwen["defaults"]["cfg"] == 1.0
        assert qwen["defaults"]["sampler"] == "euler" and qwen["defaults"]["scheduler"] == "simple"
        assert qwen["simple_advice"] == ""

        # Old DB rows stored as image are re-derived immediately for the workbench.
        for uid, label in (("c:d3", "direct3d"), ("c:p3", "pixal3d"), ("c:sdf", "sdforcer")):
            item = items[uid]
            assert item["category"] == "3d" and item["workbench_type"] == "3d", label
            assert item["supported"] is False
            assert simple_model_kind(item) == "3d"

        edit = items["c:edit"]
        assert edit["workbench_type"] == "image" and edit["supported"] is False
        assert "编辑" in str(edit["reason"])
        assert "画图环境" not in edit["simple_advice"]
        for banned in ("GGUF", "ComfyUI", "运行时", "显存"):
            assert banned not in edit["simple_advice"]

        # Simple 画图 picker chooses the supported real image model.
        image_candidates = WorkbenchPage._simple_matching_models(list(items.values()), "image")
        assert [m["uid"] for m in image_candidates][0] == "c:qwen"
        assert "c:d3" not in [m["uid"] for m in image_candidates]
    finally:
        store.close()


def test_qwen_missing_components_explains_what_is_missing(tmp_path: Path) -> None:
    comfy_root, _models = _make_models_dir(tmp_path, with_clip=False, with_vae=False)
    service, store = _service(tmp_path)
    try:
        store.upsert_model(
            _comfy_record(
                "c:qwen",
                "qwen_image_2.1_int8_convrot",
                "qwen_image_2.1_int8_convrot.safetensors",
                comfy_root=comfy_root,
            )
        )
        item = service.list_models()[0]
        assert item["supported"] is False
        reason = str(item["reason"])
        assert "文本编码器" in reason and "VAE" in reason
        advice = simple_model_advice(item)
        assert "文本编码器" in advice and "VAE" in advice
        assert "画图环境" not in advice
        for banned in ("GGUF", "ComfyUI", "运行时", "显存"):
            assert banned not in advice
        # The advice is carried by the model payload emitted by the service.
        assert item["simple_advice"] == advice
    finally:
        store.close()


def test_generic_diffusion_model_reason_names_missing_template(tmp_path: Path) -> None:
    comfy_root, models = _make_models_dir(tmp_path)
    _big_file(models / "diffusion_models" / "my_custom_unet.safetensors")
    service, store = _service(tmp_path)
    try:
        store.upsert_model(
            _comfy_record("c:custom", "my_custom_unet", "my_custom_unet.safetensors", comfy_root=comfy_root)
        )
        item = service.list_models()[0]
        assert item["supported"] is False
        reason = str(item["reason"])
        assert "工作流模板" in reason and "diffusion_models" in reason
        advice = simple_model_advice(item)
        assert "工作流模板" in advice and "画图环境" not in advice
        for banned in ("GGUF", "ComfyUI", "运行时", "显存"):
            assert banned not in advice
    finally:
        store.close()


# ------------------------------------------------------------------ _run_image
def test_qwen_run_builds_graph_saves_output_and_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    comfy_root, _models = _make_models_dir(tmp_path)
    service, store = _service(tmp_path)
    try:
        uid = "c:qwen"
        store.upsert_model(
            _comfy_record(
                uid, "qwen_image_2.1_int8_convrot", "qwen_image_2.1_int8_convrot.safetensors", comfy_root=comfy_root
            )
        )
        events: list[tuple[str, Any]] = []

        def fake_http_ok(url: str, timeout: float = 2.0) -> bool:
            events.append(("health", url))
            return url.endswith("/system_stats")

        def fake_http_json(url: str, method: str = "GET", json_body: dict | None = None, timeout: float = 10.0) -> dict:
            events.append(("json", (method, url, json_body)))
            if url.endswith("/prompt"):
                return {"prompt_id": "p-qwen", "number": 1, "node_errors": {}}
            if url.endswith("/history/p-qwen"):
                return {
                    "p-qwen": {
                        "status": {"status_str": "success", "completed": True},
                        "outputs": {
                            "10": {"images": [{"filename": "qwen_00001_.png", "subfolder": "", "type": "output"}]}
                        },
                    }
                }
            raise AssertionError(f"unexpected url {url}")

        def fake_http_request(
            url: str,
            method: str = "GET",
            json_body: dict | None = None,
            timeout: float = 10.0,
            headers: dict | None = None,
        ) -> tuple[int, bytes]:
            assert url.startswith("http://127.0.0.1:8188/view?") and "filename=qwen_00001_.png" in url
            return 200, b"\x89PNG\r\n\x1a\nqwen-image-bytes"

        monkeypatch.setattr(wb_mod, "http_ok", fake_http_ok)
        monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
        monkeypatch.setattr(wb_mod, "http_request", fake_http_request)

        # Defaults (no steps/cfg/sampler/scheduler in payload) come from the Qwen stack.
        result = service.run(uid, {"prompt": "雨夜的江南小巷，灯笼映在水面上", "negative_prompt": "模糊", "seed": 7})
        assert result["kind"] == "image" and result["status"] == "succeeded"
        saved = service.paths.outputs_dir / "workbench" / result["images"][0]["filename"]
        assert saved.is_file() and saved.read_bytes().startswith(b"\x89PNG")
        assert result["params"]["workflow"] == "qwen_image_2.1"
        assert result["params"]["unet"] == "qwen_image_2.1_int8_convrot.safetensors"
        assert result["params"]["clip"] == "qwen3vl_8b_int8_convrot.safetensors"
        assert result["params"]["vae"] == "qwen_image_2.1_vae_bf16.safetensors"
        assert result["params"]["steps"] == 30 and result["params"]["cfg"] == 1.0
        assert result["params"]["sampler"] == "euler" and result["params"]["scheduler"] == "simple"

        # Health probe happens before the workflow is submitted.
        assert events[0] == ("health", "http://127.0.0.1:8188/system_stats")
        post = [body for kind, body in events if kind == "json" and body[0] == "POST"][0]
        assert post[1] == "http://127.0.0.1:8188/prompt"
        graph = post[2]["prompt"]
        report = workflow_graph.validate_api_graph(graph)
        assert report["valid"] is True and report["unknown_nodes"] == []
        assert graph["1"]["class_type"] == "UNETLoader"
        assert graph["1"]["inputs"]["unet_name"] == "qwen_image_2.1_int8_convrot.safetensors"
        assert graph["2"]["class_type"] == "CLIPLoader"
        assert graph["2"]["inputs"] == {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image"}
        assert graph["3"]["class_type"] == "VAELoader"
        assert graph["3"]["inputs"]["vae_name"] == "qwen_image_2.1_vae_bf16.safetensors"
        assert graph["4"]["inputs"]["model"] == ["1", 0] and graph["4"]["inputs"]["shift"] == 3.1
        assert graph["5"]["inputs"]["text"] == "雨夜的江南小巷，灯笼映在水面上"
        assert graph["6"]["inputs"]["text"] == "模糊"
        assert graph["7"]["inputs"]["width"] == 1024 and graph["7"]["inputs"]["height"] == 1024
        assert graph["8"]["inputs"]["seed"] == 7 and graph["8"]["inputs"]["steps"] == 30
        assert graph["8"]["inputs"]["cfg"] == 1.0 and graph["8"]["inputs"]["sampler_name"] == "euler"
        assert graph["8"]["inputs"]["scheduler"] == "simple"
        assert graph["9"]["class_type"] == "VAEDecode" and graph["10"]["class_type"] == "SaveImage"

        history = service.history(limit=5, model_uid=uid)
        assert len(history) == 1 and history[0]["status"] == "succeeded" and history[0]["kind"] == "image"
        assert history[0]["output"]["images"][0]["filename"] == result["images"][0]["filename"]

        # Explicit width/height/steps/cfg/sampler/scheduler are honoured.
        result2 = service.run(
            uid,
            {
                "prompt": "山峰日出",
                "width": 768,
                "height": 512,
                "steps": 12,
                "cfg": 2.5,
                "seed": 99,
                "sampler": "euler_ancestral",
                "scheduler": "normal",
            },
        )
        assert result2["params"]["width"] == 768 and result2["params"]["height"] == 512
        assert result2["params"]["steps"] == 12 and result2["params"]["cfg"] == 2.5
        assert result2["params"]["sampler"] == "euler_ancestral" and result2["params"]["scheduler"] == "normal"
        post2 = [body for kind, body in events if kind == "json" and body[0] == "POST"][-1]
        graph2 = post2[2]["prompt"]
        assert graph2["7"]["inputs"]["width"] == 768 and graph2["7"]["inputs"]["height"] == 512
        assert graph2["8"]["inputs"]["steps"] == 12 and graph2["8"]["inputs"]["cfg"] == 2.5
        assert graph2["8"]["inputs"]["sampler_name"] == "euler_ancestral"
        assert graph2["8"]["inputs"]["scheduler"] == "normal" and graph2["8"]["inputs"]["seed"] == 99
    finally:
        store.close()


def test_qwen_run_checks_comfyui_health_cancel_and_unsupported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    comfy_root, _models = _make_models_dir(tmp_path)
    service, store = _service(tmp_path)
    try:
        uid = "c:qwen"
        store.upsert_model(
            _comfy_record(
                uid, "qwen_image_2.1_int8_convrot", "qwen_image_2.1_int8_convrot.safetensors", comfy_root=comfy_root
            )
        )
        monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: False)
        monkeypatch.setattr(
            wb_mod, "http_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not submit"))
        )
        with pytest.raises(WorkbenchError, match="ComfyUI 服务未运行或不可访问"):
            service.run(uid, {"prompt": "cat"})
        history = service.history(limit=5, model_uid=uid)
        assert history and history[0]["status"] == "failed"

        # Already-cancelled generation raises without submitting or recording.
        event = threading.Event()
        event.set()
        with pytest.raises(WorkbenchCancelled):
            service.run(uid, {"prompt": "cat"}, cancel_event=event)
        assert len(service.history(limit=5, model_uid=uid)) == len(history)

        # Generic template-less diffusion model fails fast with a clear message.
        store.upsert_model(
            _comfy_record("c:custom", "my_custom_unet", "my_custom_unet.safetensors", comfy_root=comfy_root)
        )
        with pytest.raises(WorkbenchError, match="该模型暂不支持此工作台操作|工作流模板"):
            service.run("c:custom", {"prompt": "cat"})
        # Qwen edit / GGUF models are not runnable as text-to-image.
        store.upsert_model(
            _comfy_record(
                "c:edit", "qwen-image-edit-2511-Q4_K_M", "qwen-image-edit-2511-Q4_K_M.gguf", comfy_root=comfy_root
            )
        )
        with pytest.raises(WorkbenchError):
            service.run("c:edit", {"prompt": "cat"})
    finally:
        store.close()


def test_shared_graph_builder_matches_drama_placeholder_shape() -> None:
    graph = build_qwen_image_graph(
        "u.safetensors",
        "c.safetensors",
        "v.safetensors",
        prompt="{{prompt}}",
        negative_prompt="{{negative_prompt}}",
        width="{{width}}",
        height="{{height}}",
        seed="{{seed}}",
        filename_prefix="lah-keyframe",
    )
    assert graph["5"]["inputs"]["text"] == "{{prompt}}"
    assert graph["7"]["inputs"]["width"] == "{{width}}"
    assert graph["8"]["inputs"]["seed"] == "{{seed}}"
    assert graph["10"]["inputs"]["filename_prefix"] == "lah-keyframe"
    assert workflow_graph.validate_api_graph(graph)["valid"] is True


def test_simple_advice_uses_truthful_custom_text() -> None:
    model = {
        "uid": "c:qwen",
        "name": "qwen_image_2.1_int8_convrot",
        "category": "image",
        "runtime": "comfyui",
        "workbench_type": "image",
        "supported": False,
        "reason": "technical reason",
        "simple_advice": "已经找到 Qwen-Image 画图主模型，但还缺少配套的 qwen 文本编码器。",
    }
    assert simple_model_advice(model) == "已经找到 Qwen-Image 画图主模型，但还缺少配套的 qwen 文本编码器。"
    # Legacy payloads without simple_advice keep the previous friendly wording.
    legacy = {k: v for k, v in model.items() if k != "simple_advice"}
    assert "画图环境" in simple_model_advice(legacy)


def test_drama_qwen_pack_still_matches_shared_helpers(tmp_path: Path) -> None:
    from local_ai_hub.drama.providers import ProviderRegistry

    _comfy_root, _models = _make_models_dir(tmp_path)
    pack = ProviderRegistry._local_qwen_image_pack({"root": str(tmp_path / "ComfyUI")})
    assert pack is not None
    assert pack["models"] == [
        "qwen_image_2.1_int8_convrot.safetensors",
        "qwen3vl_8b_int8_convrot.safetensors",
        "qwen_image_2.1_vae_bf16.safetensors",
    ]
    graph = pack["workflow"]
    assert graph["4"]["class_type"] == "ModelSamplingAuraFlow"
    assert graph["7"]["inputs"]["width"] == "{{width}}"
    assert workflow_graph.validate_api_graph(graph)["valid"] is True
