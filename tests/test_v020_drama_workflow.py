"""v0.20.0 tests: ComfyUI workflow graph detection, validation, UI→API conversion and dry-run."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from local_ai_hub.drama import workflow_graph
from local_ai_hub.drama.workflow_graph import (
    detect_format,
    resolve_pack_graph,
    trial_run,
    ui_to_api,
    validate_api_graph,
)


def test_detect_format_api_ui_unknown() -> None:
    assert detect_format({"1": {"class_type": "KSampler", "inputs": {}}}) == "api"
    assert detect_format({"nodes": [], "links": []}) == "ui"
    assert detect_format({"foo": 1}) == "unknown"
    assert detect_format(None) == "unknown"


def test_validate_api_graph_core_nodes_valid() -> None:
    graph = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "model.safetensors"}},
        "2": {"class_type": "KSampler", "inputs": {"model": ["1", 0]}},
    }
    report = validate_api_graph(graph)
    assert report["valid"] is True
    assert report["errors"] == []
    assert report["missing_models"] == []


def test_validate_api_graph_flags_unknown_nodes_and_placeholders() -> None:
    graph = {
        "1": {"class_type": "SomeCustomNode", "inputs": {"ckpt_name": "__CHECKPOINT__"}},
        "2": {"class_type": "BrokenNode", "inputs": None},
    }
    report = validate_api_graph(graph)
    assert not report["valid"]
    assert any("BrokenNode" in e for e in report["errors"])
    assert any("SomeCustomNode" in n for n in report["unknown_nodes"])
    assert any("__CHECKPOINT__" in p for p in report["placeholders"])


def test_validate_api_graph_checks_model_files_on_disk(tmp_path: Path) -> None:
    models = tmp_path / "models" / "checkpoints"
    models.mkdir(parents=True)
    (models / "real.safetensors").write_bytes(b"x")
    graph = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "real.safetensors"}},
        "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "missing.safetensors"}},
    }
    report = validate_api_graph(graph, models_dir=models.parent)
    assert any("missing.safetensors" in m for m in report["missing_models"])
    assert not any("real.safetensors" in m for m in report["missing_models"])


def test_ui_to_api_converts_plain_core_nodes_with_links() -> None:
    payload = {
        "nodes": [
            {
                "id": 1,
                "type": "CheckpointLoaderSimple",
                "inputs": [{"name": "ckpt_name", "link": None}],
                "widgets_values": ["model.safetensors"],
            },
            {"id": 2, "type": "KSampler", "inputs": [{"name": "model", "link": 0}]},
        ],
        "links": [[0, 1, 0, 2, 0, "MODEL"]],
    }
    graph, report = ui_to_api(payload)
    assert report["valid"] is True
    assert graph["1"]["class_type"] == "CheckpointLoaderSimple"
    assert graph["2"]["inputs"]["model"] == ["1", 0]


def test_ui_to_api_reports_subgraph_boundary() -> None:
    uuid_node = "12345678-1234-5678-1234-567812345678"
    payload = {
        "nodes": [
            {"id": 1, "type": uuid_node, "inputs": []},
            {"id": 2, "type": "SaveImage", "inputs": []},
        ],
        "links": [],
    }
    graph, report = ui_to_api(payload)
    assert "2" in graph  # plain core node kept
    assert "1" not in graph  # subgraph node skipped
    assert report["boundary"]
    assert "子图" in report["boundary"]


def test_resolve_pack_graph_inline_api_graph() -> None:
    pack = {"workflow": {"1": {"class_type": "KSampler", "inputs": {}}}}
    graph, report = resolve_pack_graph(pack, None)
    assert graph == pack["workflow"]
    assert report["valid"] is True


def test_resolve_pack_graph_ref_missing_file_reports_error(tmp_path: Path) -> None:
    pack = {"workflow_ref": {"path": "blueprints/ghost.json", "origin": "blueprint"}}
    graph, report = resolve_pack_graph(pack, tmp_path)
    assert graph == {}
    assert report["errors"]
    assert "不存在" in report["errors"][0]


def test_resolve_pack_graph_ref_ui_file_converts(tmp_path: Path) -> None:
    root = tmp_path / "ComfyUI"
    bp = root / "blueprints"
    bp.mkdir(parents=True)
    workflow = {
        "nodes": [
            {
                "id": 1,
                "type": "CheckpointLoaderSimple",
                "inputs": [{"name": "ckpt_name", "link": None}],
                "widgets_values": ["model.safetensors"],
            },
            {"id": 2, "type": "SaveImage", "inputs": []},
        ],
        "links": [],
    }
    (bp / "asset.json").write_text(json.dumps(workflow), encoding="utf-8")
    pack = {"workflow_ref": {"path": "blueprints/asset.json", "origin": "blueprint"}}
    graph, report = resolve_pack_graph(pack, root, models_dir=root / "models")
    assert graph, "UI 蓝图应转换为 API 图"
    assert report["valid"] is True


def test_trial_run_without_endpoint_is_dry_run() -> None:
    graph = {"1": {"class_type": "KSampler", "inputs": {}}}
    result = trial_run("", graph)
    assert result["mode"] == "dry-run"
    assert result["submitted"] is False


def test_trial_run_live_failure_records_boundary(monkeypatch: Any) -> None:
    import urllib.error

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(workflow_graph.urllib.request, "urlopen", _raise)
    result = trial_run("http://127.0.0.1:8188", {"1": {"class_type": "KSampler", "inputs": {}}})
    assert result["submitted"] is False
    assert "提交" in result["boundary"]


def test_trial_run_parses_http_error_body(monkeypatch: Any) -> None:
    import io
    import urllib.error

    body = json.dumps(
        {
            "error": {"message": "Prompt outputs failed validation", "details": "bad graph"},
            "node_errors": {"2": {"errors": [{"message": "Required input missing"}]}},
        }
    ).encode("utf-8")

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError("http://127.0.0.1:8188/prompt", 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(workflow_graph.urllib.request, "urlopen", _raise)
    result = trial_run("http://127.0.0.1:8188", {"1": {"class_type": "KSampler", "inputs": {}}})
    assert result["submitted"] is False
    assert "Prompt outputs failed validation" in result["boundary"]
    assert "2" in result["node_errors"]


def test_trial_run_polls_history_until_completed(monkeypatch: Any) -> None:
    class _Resp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

        def read(self) -> bytes:
            return self._data

    calls: list[str] = []

    def _fake_urlopen(req: Any, timeout: float = 0) -> _Resp:
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        if url.endswith("/prompt"):
            return _Resp({"prompt_id": "pid-1"})
        if url.endswith("/history/pid-1"):
            if sum(1 for c in calls if c.endswith("/history/pid-1")) == 1:
                return _Resp({})
            return _Resp({"pid-1": {"status": {"completed": True}}})
        return _Resp({})

    monkeypatch.setattr(workflow_graph.urllib.request, "urlopen", _fake_urlopen)
    result = trial_run("http://127.0.0.1:8188", {"1": {"class_type": "EmptyImage", "inputs": {}}}, timeout=2)
    assert result["submitted"] is True
    assert result["prompt_id"] == "pid-1"
    assert result["completed"] is True
    assert sum(1 for c in calls if c.endswith("/history/pid-1")) >= 2
