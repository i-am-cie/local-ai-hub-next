from __future__ import annotations

import pytest

from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.deploy.context import DeployError
from local_ai_hub.lifecycle.services import workbench as wb_mod
from local_ai_hub.lifecycle.services.workbench import WorkbenchError
from .conftest import make_hardware
from .test_deploy_engine import StubHardwareDetector


@pytest.fixture
def wb_container(app_paths):
    container = AppContainer(app_paths, hardware=StubHardwareDetector())
    yield container
    container.close()


def _add_ollama(container, uid="local:ollama:test", name="qwen3:8b"):
    container.store.upsert_model(
        {
            "uid": uid,
            "model_id": name,
            "name": name,
            "category": "text",
            "source": "discovered",
            "runtime": "ollama",
            "runtime_model": name,
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "port": 11434,
            "metadata": {"scanner": "ollama"},
        }
    )
    return uid


def test_workbench_chat_calls_ollama_and_records_history(wb_container, monkeypatch):
    uid = _add_ollama(wb_container)
    captured: dict = {}

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        captured["url"] = url
        captured["method"] = method
        captured["body"] = json_body
        return {
            "message": {"role": "assistant", "content": "你好，我是本地模型。"},
            "eval_count": 12,
            "prompt_eval_count": 8,
            "total_duration": 1_500_000_000,
            "eval_duration": 1_200_000_000,
        }

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    result = wb_container.workbench.run(uid, {"prompt": "你好", "temperature": 0.5, "max_tokens": 128})
    assert result["text"] == "你好，我是本地模型。"
    assert result["kind"] == "chat" and result["status"] == "succeeded"
    assert captured["url"] == "http://127.0.0.1:11434/api/chat"
    body = captured["body"]
    assert body["model"] == "qwen3:8b" and body["stream"] is False
    assert body["options"]["temperature"] == 0.5 and body["options"]["num_predict"] == 128
    roles = [m["role"] for m in body["messages"]]
    assert roles[0] == "system" and roles[-1] == "user"
    assert result["metrics"]["eval_count"] == 12
    history = wb_container.workbench.history(limit=5)
    assert len(history) == 1
    assert history[0]["kind"] == "chat" and history[0]["status"] == "succeeded"
    assert history[0]["output"]["text"] == "你好，我是本地模型。"

    # Multi-turn messages pass through without adding a default system prompt
    wb_container.workbench.run(
        uid,
        {
            "messages": [
                {"role": "user", "content": "第一句"},
                {"role": "assistant", "content": "回复"},
                {"role": "user", "content": "继续"},
            ]
        },
    )
    assert [m["role"] for m in captured["body"]["messages"]] == ["user", "assistant", "user"]


def test_workbench_chat_failure_is_recorded(wb_container, monkeypatch):
    uid = _add_ollama(wb_container)

    def boom(*args, **kwargs):
        raise DeployError("connection refused")

    monkeypatch.setattr(wb_mod, "http_json", boom)
    with pytest.raises(WorkbenchError, match="调用本地文本模型失败"):
        wb_container.workbench.run(uid, {"prompt": "hi"})
    history = wb_container.workbench.history(limit=5)
    assert len(history) == 1 and history[0]["status"] == "failed"
    assert "connection refused" in history[0]["error"]

    with pytest.raises(WorkbenchError, match="请输入对话内容"):
        wb_container.workbench.run(uid, {"prompt": "  "})


def test_workbench_chat_supports_llamacpp_openai_endpoint(wb_container, monkeypatch):
    uid = "local:llamacpp:qwen4-35b-a3b"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "qwen4-35b-a3b",
            "name": "qwen4-35b-a3b",
            "category": "text",
            "source": "discovered",
            "runtime": "llamacpp",
            "runtime_model": "qwen4-35b-a3b",
            "status": "running",
            "endpoint": "http://127.0.0.1:8081",
            "port": 8081,
            "metadata": {"scanner": "llamacpp"},
        }
    )
    captured: dict = {}

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        captured.update(url=url, method=method, body=json_body)
        return {
            "choices": [{"message": {"role": "assistant", "content": "你好，来自 llama.cpp。"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 6},
        }

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    models = {m["uid"]: m for m in wb_container.workbench.list_models()}
    assert models[uid]["supported"] is True and models[uid]["workbench_type"] == "chat"

    result = wb_container.workbench.run(uid, {"prompt": "你好", "temperature": 0.3, "max_tokens": 64})
    assert result["text"] == "你好，来自 llama.cpp。" and result["status"] == "succeeded"
    assert captured["url"] == "http://127.0.0.1:8081/v1/chat/completions"
    assert captured["method"] == "POST"
    body = captured["body"]
    assert body["model"] == "qwen4-35b-a3b" and body["stream"] is False
    assert body["temperature"] == 0.3 and body["max_tokens"] == 64
    assert "options" not in body  # no Ollama-style options on the OpenAI-compatible path
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][-1] == {"role": "user", "content": "你好"}
    assert result["metrics"]["prompt_eval_count"] == 10 and result["metrics"]["eval_count"] == 6

    # Bare GGUF weights without a serving endpoint stay unsupported but explain the llama-server path.
    wb_container.store.upsert_model(
        {
            "uid": "local:gguf:demo",
            "model_id": "demo",
            "name": "demo",
            "category": "text",
            "source": "discovered",
            "runtime": "gguf",
            "runtime_model": "demo.gguf",
            "status": "available",
            "endpoint": None,
            "metadata": {"scanner": "gguf-scan"},
        }
    )
    bare = {m["uid"]: m for m in wb_container.workbench.list_models()}["local:gguf:demo"]
    assert bare["supported"] is False and "llama-server" in bare["reason"]


def test_workbench_image_builds_graph_and_saves_output(wb_container, monkeypatch):
    uid = "local:comfyui:test"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "sdxl-base-1.0.safetensors",
            "name": "sdxl-base-1.0",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "sdxl-base-1.0.safetensors",
            "status": "running",
            "endpoint": "http://127.0.0.1:8188",
            "port": 8188,
            "metadata": {"scanner": "comfyui", "checkpoint_name": "sdxl-base-1.0.safetensors"},
        }
    )
    calls: list[tuple[str, str, dict | None]] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append((method, url, json_body))
        if url.endswith("/prompt"):
            return {"prompt_id": "p-123", "number": 1, "node_errors": {}}
        if url.endswith("/history/p-123"):
            return {
                "p-123": {
                    "status": {"status_str": "success", "completed": True},
                    "outputs": {
                        "9": {"images": [{"filename": "LocalAIHub_00001_.png", "subfolder": "", "type": "output"}]}
                    },
                }
            }
        raise AssertionError(f"unexpected url {url}")

    def fake_http_request(url, method="GET", json_body=None, timeout=10.0, headers=None):
        assert "/view?" in url and "filename=LocalAIHub_00001_.png" in url
        return 200, b"\x89PNG\r\n\x1a\nfake-image-bytes"

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    monkeypatch.setattr(wb_mod, "http_request", fake_http_request)
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: url.endswith("/system_stats"))

    result = wb_container.workbench.run(
        uid,
        {
            "prompt": "a cat astronaut, cinematic",
            "negative_prompt": "blurry",
            "width": 768,
            "height": 512,
            "steps": 30,
            "cfg": 6.5,
            "seed": 42,
        },
    )
    assert result["kind"] == "image" and result["status"] == "succeeded"
    assert result["params"]["seed"] == 42 and result["params"]["width"] == 768
    image = result["images"][0]
    assert image["url"].startswith("/api/workbench/outputs/")
    saved = wb_container.paths.outputs_dir / "workbench" / image["filename"]
    assert saved.is_file() and saved.read_bytes().startswith(b"\x89PNG")

    post = [c for c in calls if c[0] == "POST"][0]
    graph = post[2]["prompt"]
    assert graph["4"]["inputs"]["ckpt_name"] == "sdxl-base-1.0.safetensors"
    assert graph["6"]["inputs"]["text"] == "a cat astronaut, cinematic"
    assert graph["7"]["inputs"]["text"] == "blurry"
    assert (
        graph["3"]["inputs"]["seed"] == 42
        and graph["3"]["inputs"]["steps"] == 30
        and graph["3"]["inputs"]["cfg"] == 6.5
    )
    assert graph["5"]["inputs"]["width"] == 768 and graph["5"]["inputs"]["height"] == 512
    assert isinstance(graph["3"]["inputs"]["seed"], int)

    history = wb_container.workbench.history(limit=5, model_uid=uid)
    assert len(history) == 1 and history[0]["kind"] == "image"
    assert history[0]["output"]["images"][0]["filename"] == image["filename"]


def test_workbench_image_errors_and_unsupported_video(wb_container, monkeypatch):
    uid = "local:comfyui:test"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "sdxl.safetensors",
            "name": "sdxl",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "sdxl.safetensors",
            "status": "stopped",
            "endpoint": "http://127.0.0.1:8188",
            "metadata": {"checkpoint_name": "sdxl.safetensors"},
        }
    )
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: False)
    with pytest.raises(WorkbenchError, match="ComfyUI 服务未运行"):
        wb_container.workbench.run(uid, {"prompt": "cat"})
    history = wb_container.workbench.history(limit=5)
    assert history[0]["status"] == "failed"

    vid = "local:comfyui:video"
    wb_container.store.upsert_model(
        {
            "uid": vid,
            "model_id": "wan2.1.safetensors",
            "name": "wan2.1",
            "category": "video",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "wan2.1.safetensors",
            "status": "stopped",
            "metadata": {"checkpoint_name": "wan2.1.safetensors", "workbench_type": "video"},
        }
    )
    models = {m["uid"]: m for m in wb_container.workbench.list_models()}
    assert models[vid]["workbench_type"] == "video"
    assert models[vid]["supported"] is False and models[vid]["reason"]
    with pytest.raises(WorkbenchError, match="视频模型工作台"):
        wb_container.workbench.run(vid, {"prompt": "ocean waves"})

    unet = "local:comfyui:unet"
    wb_container.store.upsert_model(
        {
            "uid": unet,
            "model_id": "flux1-dev.safetensors",
            "name": "flux1-dev",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "flux1-dev.safetensors",
            "status": "stopped",
            "metadata": {"needs_workflow_template": True},
        }
    )
    models = {m["uid"]: m for m in wb_container.workbench.list_models()}
    assert models[unet]["supported"] is False and "工作流模板" in models[unet]["reason"]


def test_workbench_image_uses_configured_port_for_legacy_record(wb_container, monkeypatch):
    uid = "local:comfyui:legacy"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "sdxl-base-1.0.safetensors",
            "name": "sdxl-base-1.0",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "sdxl-base-1.0.safetensors",
            "status": "running",
            "endpoint": "http://127.0.0.1:8188",
            "port": 8188,
            "metadata": {"scanner": "comfyui", "checkpoint_name": "sdxl-base-1.0.safetensors"},
        }
    )
    wb_container.settings.update({"workbench": {"comfyui_port": 8199}})
    calls: list[tuple[str, str, dict | None]] = []
    health_calls: list[str] = []

    def fake_http_json(url, method="GET", json_body=None, timeout=10.0):
        calls.append((method, url, json_body))
        if url == "http://127.0.0.1:8199/prompt":
            return {"prompt_id": "p-8199", "node_errors": {}}
        if url == "http://127.0.0.1:8199/history/p-8199":
            return {
                "p-8199": {
                    "status": {"status_str": "success", "completed": True},
                    "outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}},
                }
            }
        raise AssertionError(f"unexpected url {url}")

    def fake_http_request(url, method="GET", json_body=None, timeout=10.0, headers=None):
        assert url.startswith("http://127.0.0.1:8199/view?")
        return 200, b"png-bytes"

    def fake_http_ok(url, timeout=2.0):
        health_calls.append(url)
        return url == "http://127.0.0.1:8199/system_stats"

    monkeypatch.setattr(wb_mod, "http_json", fake_http_json)
    monkeypatch.setattr(wb_mod, "http_request", fake_http_request)
    monkeypatch.setattr(wb_mod, "http_ok", fake_http_ok)

    result = wb_container.workbench.run(uid, {"prompt": "cat"})
    assert result["status"] == "succeeded"
    assert result["params"]["endpoint"] == "http://127.0.0.1:8199"
    assert health_calls == ["http://127.0.0.1:8199/system_stats"]
    assert all(url.startswith("http://127.0.0.1:8199/") for _method, url, _body in calls)


def test_workbench_image_error_reports_configured_port(wb_container, monkeypatch):
    uid = "local:comfyui:port-error"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "sdxl.safetensors",
            "name": "sdxl",
            "category": "image",
            "source": "discovered",
            "runtime": "comfyui",
            "runtime_model": "sdxl.safetensors",
            "status": "stopped",
            "endpoint": "http://127.0.0.1:8188",
            "port": 8188,
            "metadata": {"checkpoint_name": "sdxl.safetensors"},
        }
    )
    wb_container.settings.update({"workbench": {"comfyui_port": 8199}})
    probed: list[str] = []
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: probed.append(url) or False)
    with pytest.raises(WorkbenchError) as excinfo:
        wb_container.workbench.run(uid, {"prompt": "cat"})
    message = str(excinfo.value)
    assert probed == ["http://127.0.0.1:8199/system_stats"]
    assert "http://127.0.0.1:8199" in message and "8188" not in message


def _make_fake_comfyui(tmp_path):
    root = tmp_path / "ComfyUI"
    (root / "models").mkdir(parents=True)
    (root / "main.py").write_text("print('fake comfy')\n", encoding="utf-8")
    embedded = tmp_path / "python_embeded"
    embedded.mkdir()
    (embedded / "python.exe").write_bytes(b"fake")
    workflows = root / "user" / "default" / "workflows" / "sun" / "favorite"
    workflows.mkdir(parents=True)
    (workflows / "a.json").write_text("{}", encoding="utf-8")
    (workflows / "b.jsonc").write_text("{}", encoding="utf-8")
    return root


def test_workbench_comfyui_status_and_enter_existing(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    wb_container.settings.update({"workbench": {"comfyui_dir": str(root), "comfyui_port": 8199}})
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: True)
    status = wb_container.workbench.comfyui_status()
    assert status["installed"] is True and status["running"] is True
    assert status["available"] is True
    assert status["root"] == str(root.resolve())
    assert status["port"] == 8199 and status["url"] == "http://127.0.0.1:8199"
    assert status["workflow_count"] == 2
    assert status["workflows"] == ["sun/favorite/a.json", "sun/favorite/b.jsonc"]
    assert status["workflows_dir"].endswith("user\\default\\workflows") or status["workflows_dir"].endswith(
        "user/default/workflows"
    )
    assert status["python"].endswith("python.exe")

    called: list[dict] = []
    monkeypatch.setattr(
        wb_container.workbench._proc, "start_background", lambda *a, **k: called.append({"a": a, "k": k}) or 111
    )
    entered = wb_container.workbench.enter_comfyui()
    assert entered["started"] is False and entered["pid"] is None
    assert entered["url"] == "http://127.0.0.1:8199"
    assert called == []


def test_workbench_comfyui_starts_portable_service(wb_container, tmp_path, monkeypatch):
    # Keep this test independent of a real ComfyUI listening on the workstation.
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    root = _make_fake_comfyui(tmp_path)
    wb_container.settings.update({"workbench": {"comfyui_dir": str(root), "comfyui_port": 8199}})
    state = {"started": False}
    calls: list[dict] = []

    def fake_http_ok(url, timeout=2.0):
        return bool(state["started"]) if url.endswith("/system_stats") else False

    def fake_start(key, args, *, cwd=None, log_path=None, env=None):
        calls.append({"key": key, "args": args, "cwd": cwd, "log_path": log_path})
        state["started"] = True
        return 4321

    monkeypatch.setattr(wb_mod, "http_ok", fake_http_ok)
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(wb_container.workbench._proc, "start_background", fake_start)
    monkeypatch.setattr(wb_container.workbench._proc, "is_running", lambda key: True)

    entered = wb_container.workbench.enter_comfyui(wait_seconds=2.0)
    assert entered["started"] is True and entered["pid"] == 4321
    assert entered["running"] is True and entered["url"] == "http://127.0.0.1:8199"
    assert calls and calls[0]["key"] == "comfyui-8199"
    assert calls[0]["cwd"] == str(root.resolve())
    args = calls[0]["args"]
    assert args[0].endswith("python.exe") and args[1] == "-s"
    assert args[2] == str(root.resolve() / "main.py")
    assert "--port" in args and "8199" in args and "--listen" in args and "127.0.0.1" in args
    assert "--cache-none" in args and "--windows-standalone-build" in args and "--disable-auto-launch" in args
    assert str(calls[0]["log_path"]).endswith("comfyui-8199.log")


def test_workbench_comfyui_enter_errors_and_exit(wb_container, tmp_path, monkeypatch):
    root = _make_fake_comfyui(tmp_path)
    monkeypatch.setattr(wb_mod, "http_ok", lambda url, timeout=2.0: False)

    # Invalid configured directory is reported explicitly.
    wb_container.settings.update({"workbench": {"comfyui_dir": str(tmp_path / "missing")}})
    with pytest.raises(WorkbenchError, match="目录无效"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.3)
    assert wb_container.workbench.comfyui_status()["configured_missing"] is True

    # No local install and no running service.
    wb_container.settings.update({"workbench": {"comfyui_dir": ""}})
    monkeypatch.setattr(wb_mod, "find_comfyui_roots", lambda paths, extra: [])
    with pytest.raises(WorkbenchError, match="未检测到本机 ComfyUI"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.3)

    # Installed but autostart disabled.
    wb_container.settings.update({"workbench": {"comfyui_dir": str(root), "comfyui_autostart": False}})
    with pytest.raises(WorkbenchError, match="自动启动 ComfyUI"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.3)

    # Occupied port should not launch a duplicate heavy instance.
    wb_container.settings.update({"workbench": {"comfyui_dir": str(root), "comfyui_autostart": True}})
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: True)
    with pytest.raises(WorkbenchError, match="已被占用"):
        wb_container.workbench.enter_comfyui(wait_seconds=0.3)

    # Process exits before becoming healthy.
    monkeypatch.setattr(wb_mod, "port_in_use", lambda port: False)
    monkeypatch.setattr(wb_container.workbench._proc, "start_background", lambda *a, **k: 99)
    monkeypatch.setattr(wb_container.workbench._proc, "is_running", lambda key: False)
    log_path = wb_container.paths.logs_dir / "comfyui-8188.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("boom at startup", encoding="utf-8")
    with pytest.raises(WorkbenchError, match="提前退出") as excinfo:
        wb_container.workbench.enter_comfyui(wait_seconds=1.0)
    assert "boom at startup" in str(excinfo.value)


def test_workbench_lists_managed_ollama_model(wb_container):
    uid = "managed:qwen3-0.6b"
    wb_container.store.upsert_model(
        {
            "uid": uid,
            "model_id": "qwen3-0.6b",
            "name": "Qwen3 0.6B",
            "category": "text",
            "source": "managed",
            "runtime": "ollama",
            "runtime_model": "qwen3:0.6b",
            "status": "running",
            "endpoint": "http://127.0.0.1:11434",
            "metadata": {"workbench_type": "chat"},
        }
    )
    models = wb_container.workbench.list_models()
    assert len(models) == 1
    entry = models[0]
    assert entry["supported"] is True and entry["workbench_type"] == "chat"
    assert entry["defaults"]["temperature"] == 0.7
    assert "max_tokens" in entry["defaults"]
