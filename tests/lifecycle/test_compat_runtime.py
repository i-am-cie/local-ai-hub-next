"""Domain 1 runtime compatibility regressions.

Covers the ``runtime.python_exe`` settings section, discovery-cache clearing on
switch, top-level / nested override resolution, the pure ``compat_notes``
conclusion logic, and ComfyUI fallback-port persistence. No real interpreter
probe, network or model download is involved: subprocess discovery is avoided
and caches are pre-populated with sentinel values.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_ai_hub import config as hub_config
from local_ai_hub.compat_notes import restricted_python_notes, summarize_compatibility
from local_ai_hub.lifecycle.deploy import envpython
from local_ai_hub.lifecycle.services.settings_service import (
    SettingsError,
    SettingsService,
    persist_workbench_comfyui_port,
)


# ----------------------------------------------------------------- settings


def test_runtime_section_defaults_and_describe(app_paths) -> None:
    svc = SettingsService(app_paths.settings_file)
    desc = svc.describe()
    assert desc["runtime"] == {"python_exe": ""}
    assert svc.get()["runtime"] == {"python_exe": ""}


def test_runtime_python_exe_keeps_chinese_space_path_and_strips(app_paths) -> None:
    svc = SettingsService(app_paths.settings_file)
    svc.update({"runtime": {"python_exe": "  D:\\AI 工具\\Python 3.11\\python.exe  "}})
    assert svc.get()["runtime"]["python_exe"] == "D:\\AI 工具\\Python 3.11\\python.exe"


@pytest.mark.parametrize("bad", [123, True, None, ["python"]])
def test_runtime_python_exe_rejects_non_string(app_paths, bad: object) -> None:
    svc = SettingsService(app_paths.settings_file)
    with pytest.raises(SettingsError):
        svc.update({"runtime": {"python_exe": bad}})


def test_runtime_python_exe_rejects_too_long(app_paths) -> None:
    svc = SettingsService(app_paths.settings_file)
    with pytest.raises(SettingsError):
        svc.update({"runtime": {"python_exe": "x" * 1025}})


def test_legacy_settings_without_runtime_gets_default(tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps({"mode": "simple"}), encoding="utf-8")
    svc = SettingsService(settings_file)
    assert svc.get()["runtime"] == {"python_exe": ""}


# ------------------------------------------------------------- cache clearing


def test_changing_python_exe_clears_discovery_caches(app_paths) -> None:
    envpython._DISCOVERY_CACHE[("env", "old")] = ()
    hub_config._SYSTEM_PYTHON_CACHE[("env", "old")] = "C:\\old\\python.exe"
    svc = SettingsService(app_paths.settings_file)
    svc.update({"runtime": {"python_exe": "C:\\fake\\python.exe"}})
    assert envpython._DISCOVERY_CACHE == {}
    assert hub_config._SYSTEM_PYTHON_CACHE == {}


def test_no_op_python_update_keeps_working(app_paths) -> None:
    svc = SettingsService(app_paths.settings_file)
    svc.update({"runtime": {"python_exe": ""}})
    assert svc.get()["runtime"]["python_exe"] == ""


# ------------------------------------------------------------ override lookup


def test_configured_python_exe_reads_nested_runtime_and_top_level() -> None:
    assert (
        hub_config.configured_python_exe({"runtime": {"python_exe": "D:\\py\\python.exe"}})
        == "D:\\py\\python.exe"
    )
    assert hub_config.configured_python_exe({"python_exe": "D:\\top\\python.exe"}) == "D:\\top\\python.exe"
    assert hub_config.configured_python_exe({}) == ""


def test_discover_python_exe_uses_nested_runtime_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LAH_PYTHON", raising=False)
    path, source = hub_config.discover_python_exe({"runtime": {"python_exe": "D:\\py\\python.exe"}})
    assert path == "D:\\py\\python.exe"
    assert source == "configured"


def test_envpython_discovery_key_reads_nested_runtime() -> None:
    key = envpython._discovery_key({"runtime": {"python_exe": "D:\\py\\python.exe"}})
    assert key == ("", "D:\\py\\python.exe")
    top = envpython._discovery_key({"python_exe": "D:\\top\\python.exe"})
    assert top == ("", "D:\\top\\python.exe")


# ------------------------------------------------------------ compat_notes


def test_supported_cuda_has_no_hardware_warning() -> None:
    result = summarize_compatibility(
        {
            "os_name": "Windows",
            "accelerator": {
                "has_cuda": True,
                "compatibility": "supported",
                "compatibility_label": "CUDA 加速可用",
            },
        },
        python={"exe": "D:\\py\\python.exe", "version": "3.11"},
    )
    assert result["level"] == "supported"
    assert not [n for n in result["notes"] if n["severity"] in ("warning", "error")]


def test_cpu_only_and_amd_notes_present() -> None:
    cpu = summarize_compatibility({"accelerator": {"has_cuda": False, "vendor": None}})
    assert any(n["id"] == "cpu-only" for n in cpu["notes"])
    amd = summarize_compatibility({"accelerator": {"has_cuda": False, "vendor": "amd"}})
    assert any(n["id"] == "amd-gpu" for n in amd["notes"])


def test_nvidia_driver_broken_is_warning() -> None:
    result = summarize_compatibility(
        {"accelerator": {"has_cuda": False, "nvidia_driver_broken": True, "vendor": "nvidia"}}
    )
    assert any(n["id"] == "nvidia-driver-broken" for n in result["notes"])


def test_python_missing_and_old_version() -> None:
    missing = summarize_compatibility(python={"exe": None, "version": None})
    assert missing["python"]["available"] is False
    assert any(n["id"] == "python" and n["severity"] == "error" for n in missing["notes"])

    old = summarize_compatibility(python={"exe": "D:\\py\\python.exe", "version": "3.10"})
    assert old["python"]["ok"] is False
    assert any(n["id"] == "python" and n["severity"] == "warning" for n in old["notes"])


def test_compat_notes_tolerate_empty_input() -> None:
    result = summarize_compatibility()
    assert result["level"] in ("supported", "degraded")
    assert isinstance(result["notes"], list)
    assert result["python"]["available"] is False


def test_restricted_python_notes_skip_unsupported() -> None:
    models = [
        {
            "id": "triposg",
            "name": "TripoSG",
            "deploy": {
                "python": {
                    "compat_status": "restricted",
                    "supported_pythons": ["3.10"],
                    "compat_note": "numpy 约束",
                }
            },
        },
        {"id": "plain", "name": "Plain", "deploy": {"python": {"compat_status": "supported"}}},
        {"id": "no-deploy", "name": "NoDeploy"},
    ]
    notes = restricted_python_notes(models)
    assert len(notes) == 1
    assert "TripoSG" in notes[0]["detail"]


# ------------------------------------------------------- port persistence


def test_persist_workbench_comfyui_port_writes_settings_file(tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps({"workbench": {"comfyui_port": 8188}}), encoding="utf-8")
    persist_workbench_comfyui_port(settings_file, 8201)
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored["workbench"]["comfyui_port"] == 8201


def test_persist_port_tolerates_corrupt_file(tmp_path: Path) -> None:
    settings_file = tmp_path / "settings.json"
    settings_file.write_text("{not json", encoding="utf-8")
    persist_workbench_comfyui_port(settings_file, 8201)
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored["workbench"]["comfyui_port"] == 8201
