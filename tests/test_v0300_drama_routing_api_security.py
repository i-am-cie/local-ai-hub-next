"""v0.30.0 AI 漫剧：阶段本地 / 云端路由 REST API 与安全回归测试。

离线运行：临时数据目录、Stub 硬件检测器、``LAH_DISABLE_NETWORK=1``；
不发起真实网络请求、不探测、不调用真实模型。覆盖：

- 默认路由全部为 ``local``，云端支持阶段（script / assets / keyframe / voice）
  标记正确，其余阶段不可切云端；
- 注册公网 OpenAI 端点后，路由选项回显 ``api_key_set``，响应正文与项目导出
  均不含明文密钥（密钥只留在 EndpointService 密封记录里）；
- PUT 成功切换云端（含 voice 字段）、切回本地时清空 endpoint / model / voice；
- 私网端点、未启用端点、缺模型、不支持云端的阶段、未知阶段、非对象请求体
  返回 400 且中文错误可读；
- 请求体夹带 ``api_key`` / ``secret`` / ``headers`` / ``token`` 被忽略，
  项目文件、API 响应、导出包、项目目录落盘文件均无明文；
- PATCH 项目 settings 注入密钥后，导出与落盘同样无明文；
- 云端路由指向已删除端点时，解析 provider 不回退本地 / 占位 provider。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_ai_hub.drama.providers import ProviderError
from local_ai_hub.lifecycle.config import AppPaths as LifecyclePaths
from local_ai_hub.lifecycle.container import AppContainer
from local_ai_hub.lifecycle.main import create_app
from local_ai_hub.lifecycle.services.endpoints import EndpointService

from .lifecycle.test_deploy_engine import StubHardwareDetector

SECRET = "sk-test-secret-123456"
SECRET_TOKEN = "secret-token-abcxyz-789"
CLOUD_STAGES = ("script", "assets", "keyframe", "voice")
ALL_STAGES = (
    "script",
    "assets",
    "whitebox",
    "keyframe",
    "video",
    "voice",
    "upscale",
    "compose",
)


# --------------------------------------------------------------------- fixtures
@pytest.fixture
def api_container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppContainer:
    monkeypatch.setenv("LAH_DISABLE_NETWORK", "1")
    c = AppContainer(LifecyclePaths.resolve(data_dir=tmp_path / "lifecycle"), hardware=StubHardwareDetector())
    yield c
    c.close()


@pytest.fixture
def client(api_container: AppContainer) -> TestClient:
    app = create_app(api_container)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as http:
        yield http


@pytest.fixture
def pid(client: TestClient) -> str:
    created = client.post(
        "/api/drama/projects", json={"title": "路由安全测试项目", "genre": "urban-reversal", "episodes": 1}
    ).json()["project"]
    return str(created["id"])


# --------------------------------------------------------------------- helpers
def _stage_entry(stages: list[dict[str, Any]], stage: str) -> dict[str, Any]:
    for entry in stages:
        if entry.get("id") == stage or entry.get("stage") == stage:
            return entry
    return {}


def _cloud_flag(entry: dict[str, Any]) -> bool | None:
    for key in ("cloud_supported", "cloud_eligible", "supports_cloud", "cloud_allowed"):
        if key in entry:
            return bool(entry[key])
    return None


def _register_public_endpoint(
    container: AppContainer,
    *,
    name: str = "云端测试端点",
    base_url: str = "https://api.example.com/v1",
    model: str = "gpt-4o-mini",
    api_key: str = SECRET,
    enabled: bool = True,
    allow_remote: bool = True,
) -> dict[str, Any]:
    service = EndpointService(container.paths)
    return service.add_endpoint(
        {
            "name": name,
            "base_url": base_url,
            "protocol": "openai",
            "model": model,
            "api_key": api_key,
            "enabled": enabled,
            "allow_remote": allow_remote,
        }
    )


def _iter_text_files(root: Path):
    if not root.is_dir():
        return
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        yield path, text


def _assert_no_secret_in_text(text: str, where: str) -> None:
    for leak in (SECRET, SECRET_TOKEN):
        assert leak not in text, f"{where} 中出现明文密钥：{leak}"


# --------------------------------------------------------------------- default routing
def test_default_routing_all_local_and_cloud_flags(client: TestClient, pid: str) -> None:
    resp = client.get(f"/api/drama/projects/{pid}/routing")
    assert resp.status_code == 200, resp.text
    routing = resp.json()

    stages = routing.get("stages") or []
    assert len(stages) == 8, stages
    stage_ids = [entry.get("id") or entry.get("stage") for entry in stages]
    assert tuple(stage_ids) == ALL_STAGES

    for stage in ALL_STAGES:
        entry = _stage_entry(stages, stage)
        assert entry, f"缺少阶段 {stage} 的路由项"
        # 默认全部本地。
        assert entry.get("mode") == "local", f"{stage} 默认应为 local"
        flag = _cloud_flag(entry)
        assert flag is not None, f"{stage} 缺少云端支持标记"
        assert flag == (stage in CLOUD_STAGES), f"{stage} 云端支持标记错误"

    external_notice = str(routing.get("external_notice") or "")
    assert external_notice.strip(), "external_notice 不应为空"
    _assert_no_secret_in_text(resp.text, "默认路由响应")
    assert isinstance(routing.get("has_cloud_routes"), bool)
    assert isinstance(routing.get("active_cloud_stages"), list)


def test_registered_public_endpoint_exposed_without_secret(
    client: TestClient, api_container: AppContainer, pid: str
) -> None:
    endpoint = _register_public_endpoint(api_container)
    endpoint_id = str(endpoint["id"])

    routing = client.get(f"/api/drama/projects/{pid}/routing").json()
    endpoints = routing.get("endpoints") or []
    assert endpoints, "注册端点后路由选项应返回端点列表"
    record = next((e for e in endpoints if e.get("id") == endpoint_id), None)
    assert record is not None, "路由选项中找不到已注册端点"

    assert record.get("api_key_set") is True
    # 视图层绝不回传明文密钥或密钥字段。
    assert "api_key" not in record
    assert "secret" not in record
    assert record.get("base_url") == "https://api.example.com/v1"
    _assert_no_secret_in_text(json.dumps(routing, ensure_ascii=False), "端点列表响应")

    # 密钥只允许存在于 EndpointService 密封记录文件中。
    endpoints_file = Path(api_container.paths.data_dir) / "endpoints.json"
    assert endpoints_file.is_file()
    endpoints_text = endpoints_file.read_text(encoding="utf-8")
    assert SECRET in endpoints_text, "端点注册表应保存密钥（密封记录）"


# --------------------------------------------------------------------- successful PUT
def test_put_script_cloud_success_and_routing_reflected(
    client: TestClient, api_container: AppContainer, pid: str
) -> None:
    endpoint = _register_public_endpoint(api_container)
    endpoint_id = str(endpoint["id"])

    resp = client.put(
        f"/api/drama/projects/{pid}/routing/script",
        json={"mode": "cloud", "endpoint_id": endpoint_id, "model": "gpt-4o-mini"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    project = body["project"]
    route = project["settings"]["stage_routing"]["script"]
    assert route["mode"] == "cloud"
    assert route["endpoint_id"] == endpoint_id
    assert route["model"] == "gpt-4o-mini"
    assert route["voice"] == ""

    # 回显的 routing 阶段项与项目一致。
    routing_entry = _stage_entry(body["routing"]["stages"], "script")
    assert routing_entry.get("mode") == "cloud"
    assert routing_entry.get("endpoint_id") == endpoint_id
    assert body["routing"]["has_cloud_routes"] is True
    assert "script" in body["routing"]["active_cloud_stages"]
    _assert_no_secret_in_text(resp.text, "PUT 云端响应")


def test_put_voice_cloud_keeps_voice(client: TestClient, api_container: AppContainer, pid: str) -> None:
    endpoint = _register_public_endpoint(api_container)
    endpoint_id = str(endpoint["id"])

    resp = client.put(
        f"/api/drama/projects/{pid}/routing/voice",
        json={
            "mode": "cloud",
            "endpoint_id": endpoint_id,
            "model": "tts-model",
            "voice": "zh-CN-xiaoxiao",
        },
    )
    assert resp.status_code == 200, resp.text
    route = resp.json()["project"]["settings"]["stage_routing"]["voice"]
    assert route["mode"] == "cloud"
    assert route["endpoint_id"] == endpoint_id
    assert route["model"] == "tts-model"
    assert route["voice"] == "zh-CN-xiaoxiao"


def test_put_local_clears_endpoint_model_voice(client: TestClient, api_container: AppContainer, pid: str) -> None:
    endpoint = _register_public_endpoint(api_container)
    endpoint_id = str(endpoint["id"])

    cloud = client.put(
        f"/api/drama/projects/{pid}/routing/script",
        json={"mode": "cloud", "endpoint_id": endpoint_id, "model": "gpt-4o-mini"},
    )
    assert cloud.status_code == 200, cloud.text

    back = client.put(
        f"/api/drama/projects/{pid}/routing/script",
        json={"mode": "local"},
    )
    assert back.status_code == 200, back.text
    route = back.json()["project"]["settings"]["stage_routing"]["script"]
    assert route["mode"] == "local"
    assert route["endpoint_id"] == ""
    assert route["model"] == ""
    assert route["voice"] == ""


# --------------------------------------------------------------------- rejected PUT
def _bad_put(client: TestClient, pid: str, stage: str, body: Any) -> dict[str, Any]:
    resp = client.put(f"/api/drama/projects/{pid}/routing/{stage}", json=body)
    assert resp.status_code == 400, f"期望 400，实际 {resp.status_code}：{resp.text}"
    detail = str(resp.json().get("detail") or "")
    assert detail.strip(), "错误信息不应为空"
    return resp.json()


def test_put_rejects_private_endpoint(client: TestClient, api_container: AppContainer, pid: str) -> None:
    private = EndpointService(api_container.paths).add_endpoint(
        {
            "name": "本机端点",
            "base_url": "http://127.0.0.1:8081/v1",
            "protocol": "openai",
            "model": "local-model",
            "allow_remote": False,
        }
    )
    result = _bad_put(
        client,
        pid,
        "script",
        {"mode": "cloud", "endpoint_id": private["id"], "model": "local-model"},
    )
    assert "内网" in json.dumps(result, ensure_ascii=False) or "本地" in json.dumps(result, ensure_ascii=False)


def test_put_rejects_disabled_endpoint(client: TestClient, api_container: AppContainer, pid: str) -> None:
    endpoint = _register_public_endpoint(api_container, enabled=False)
    _bad_put(
        client,
        pid,
        "script",
        {"mode": "cloud", "endpoint_id": endpoint["id"], "model": "gpt-4o-mini"},
    )


def test_put_rejects_cloud_without_model(client: TestClient, api_container: AppContainer, pid: str) -> None:
    # 端点自身也未配置模型、环节路由又未指定模型时，云端模型名为空 → 400。
    endpoint = _register_public_endpoint(api_container, name="无模型端点", model="")
    result = _bad_put(
        client,
        pid,
        "script",
        {"mode": "cloud", "endpoint_id": endpoint["id"], "model": ""},
    )
    assert "模型" in json.dumps(result, ensure_ascii=False)


def test_put_rejects_unsupported_stage_cloud(client: TestClient, api_container: AppContainer, pid: str) -> None:
    endpoint = _register_public_endpoint(api_container)
    for stage in ("whitebox", "video", "upscale", "compose"):
        _bad_put(
            client,
            pid,
            stage,
            {"mode": "cloud", "endpoint_id": endpoint["id"], "model": "gpt-4o-mini"},
        )


def test_put_rejects_unknown_stage_and_non_object_body(client: TestClient, pid: str) -> None:
    _bad_put(client, pid, "not-a-stage", {"mode": "cloud"})
    resp = client.put(f"/api/drama/projects/{pid}/routing/script", json="not-an-object")
    assert resp.status_code == 400, resp.text


# --------------------------------------------------------------------- secret hygiene
def test_sensitive_payload_dropped_from_project_response_export_and_disk(
    client: TestClient, api_container: AppContainer, pid: str
) -> None:
    endpoint = _register_public_endpoint(api_container)
    endpoint_id = str(endpoint["id"])

    resp = client.put(
        f"/api/drama/projects/{pid}/routing/script",
        json={
            "mode": "cloud",
            "endpoint_id": endpoint_id,
            "model": "gpt-4o-mini",
            "api_key": SECRET,
            "secret": SECRET_TOKEN,
            "token": SECRET_TOKEN,
            "headers": {"Authorization": f"Bearer {SECRET}", "X-Api-Key": SECRET},
        },
    )
    assert resp.status_code == 200, resp.text
    _assert_no_secret_in_text(resp.text, "夹带敏感字段的 PUT 响应")

    route = resp.json()["project"]["settings"]["stage_routing"]["script"]
    assert set(route) <= {"mode", "endpoint_id", "model", "voice"}
    assert "api_key" not in route and "secret" not in route and "headers" not in route

    # 项目记录（经服务层重读）同样不含密钥。
    project = api_container.drama.get_project(pid)
    _assert_no_secret_in_text(json.dumps(project, ensure_ascii=False), "服务层项目记录")

    # 导出包不含明文。
    export = client.get(f"/api/drama/projects/{pid}/export").json()
    _assert_no_secret_in_text(json.dumps(export, ensure_ascii=False), "项目导出包")

    # 项目目录下所有落盘文件均无明文；密钥只在端点注册表文件中。
    project_dir = api_container.drama.store.project_dir(pid)
    for path, text in _iter_text_files(project_dir):
        _assert_no_secret_in_text(text, f"落盘文件 {path.name}")


def test_patch_project_settings_injection_leaves_no_secret_on_disk(
    client: TestClient, api_container: AppContainer, pid: str
) -> None:
    resp = client.patch(
        f"/api/drama/projects/{pid}",
        json={
            "settings": {
                "providers": {
                    "llm": {
                        "mode": "cloud",
                        "api_key": SECRET,
                        "token": SECRET_TOKEN,
                        "headers": {"Authorization": f"Bearer {SECRET}"},
                    }
                },
                "stage_routing": {"script": {"mode": "cloud", "endpoint_id": "ghost", "api_key": SECRET}},
                "api_key": SECRET,
                "secret": SECRET_TOKEN,
            }
        },
    )
    assert resp.status_code == 200, resp.text
    _assert_no_secret_in_text(resp.text, "PATCH 注入响应")

    export = client.get(f"/api/drama/projects/{pid}/export").json()
    _assert_no_secret_in_text(json.dumps(export, ensure_ascii=False), "注入后导出包")

    project = api_container.drama.get_project(pid)
    raw_text = json.dumps(project, ensure_ascii=False)
    _assert_no_secret_in_text(raw_text, "注入后项目记录")

    project_dir = api_container.drama.store.project_dir(pid)
    for path, text in _iter_text_files(project_dir):
        _assert_no_secret_in_text(text, f"注入后落盘文件 {path.name}")


# --------------------------------------------------------------------- no local fallback
def test_cloud_failure_does_not_fall_back_to_local(api_container: AppContainer, pid: str) -> None:
    """云端路由指向已删除端点时，解析不得回退本地 / 占位 provider。

    后端最终行为二选一：要么 resolve 抛 ``ProviderError``；要么返回一个云端
    provider（执行时才真正失败），但绝不返回本地或占位实现。
    """

    service = api_container.drama
    project = service.get_project(pid)
    project.setdefault("settings", {}).setdefault("stage_routing", {})
    project["settings"]["stage_routing"]["script"] = {
        "mode": "cloud",
        "endpoint_id": "endpoint:ghost-deleted",
        "model": "ghost-model",
        "voice": "",
    }
    service.store.save_project(project)
    project = service.get_project(pid)

    resolved: Any = None
    try:
        resolved = service.providers.resolve("llm", project)
    except ProviderError:
        return  # 行为 A：直接抛错，不回退本地。

    # 行为 B：返回云端 provider；必须可辨识为云端，且不是本地 / 占位实现。
    assert resolved is not None, "云端失败时不应返回 None（占位 provider）"
    provider_id = str(getattr(resolved, "provider_id", "") or "")
    assert not provider_id.startswith("llm:"), f"不应回退到本地 provider：{provider_id}"
    assert not provider_id.startswith("tts:"), f"不应回退到本地 TTS：{provider_id}"
    record = getattr(resolved, "_record", None) or getattr(resolved, "_cfg", None) or {}
    if isinstance(record, dict):
        assert str(record.get("protocol") or "") != "local"
