"""Normalize runtime/deploy status in the bundled model profile database.

The research database intentionally covers more models than the runtime can
install or test.  This script separates:
  * supported  - in the core/lifecycle catalog with a real deploy adapter
  * research   - knowledge-only extension, never offered as one-click deploy
  * unsupported- retired entry / historical weights removed
It is idempotent and refreshes content_sha256.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src" / "local_ai_hub" / "data"
PROFILES = DATA / "model_profiles.json"
HARDWARE = DATA / "hardware_profiles.json"
CORE = DATA / "model_catalog.json"
LIFE = ROOT / "src" / "local_ai_hub" / "lifecycle" / "data" / "model_catalog.json"


def _adapter_for(model: dict[str, Any]) -> str:
    raw_deploy: Any = model.get("deploy")
    deploy: dict[str, Any] = raw_deploy if isinstance(raw_deploy, dict) else {}
    keys = [k for k in ("ollama", "llama_cpp", "comfyui", "python") if deploy.get(k)]
    if keys:
        return keys[0]
    return str(model.get("runtime") or "")


def main() -> None:
    doc = json.loads(PROFILES.read_text(encoding="utf-8"))
    core = json.loads(CORE.read_text(encoding="utf-8"))
    life = json.loads(LIFE.read_text(encoding="utf-8"))
    catalog: dict[str, tuple[dict[str, Any], str]] = {}
    for source, models in (("core", core.get("models") or []), ("lifecycle", life.get("models") or [])):
        for model in models:
            mid = str(model.get("id") or "")
            if not mid:
                continue
            prev = catalog.get(mid)
            if prev is None or source == "core":
                catalog[mid] = (model, source)

    changed = 0
    counts: dict[str, int] = {}
    for profile in doc.get("profiles") or []:
        mid = str(profile.get("id") or "")
        aliases = [str(a) for a in (profile.get("aliases") or [])]
        matches: list[tuple[dict[str, Any], str]] = []
        for key in [mid, *aliases]:
            if key in catalog and catalog[key] not in matches:
                matches.append(catalog[key])
        lifecycle_status = str(profile.get("lifecycle_status") or "active")
        local_status = str(profile.get("local_status") or "")
        retired = lifecycle_status == "retired" or local_status in {
            "weights_deleted_2026_12_24",
        }
        historical = local_status == "historical_weights_deleted"
        if retired or historical:
            runtime_status = "unsupported"
            adapter = ""
            note = (
                "已退役或历史权重已清理，不进入部署/推荐池" if retired else "历史 A/B 权重已清理，仅保留研究档案与证据"
            )
        elif matches:
            runtime_status = "supported"
            adapter = next((_adapter_for(m) for m, _s in matches if _adapter_for(m)), "")
            note = "已接入目录与部署/检测适配，可进入一键推荐与测试候选池"
        else:
            runtime_status = "research"
            adapter = ""
            note = "研究候选，尚未接入目录部署链路；不进入一键推荐与测试池"
        raw_resources: Any = profile.get("resources")
        resources: dict[str, Any] = raw_resources if isinstance(raw_resources, dict) else {}
        raw_weights: Any = resources.get("weights")
        weights: dict[str, Any] = raw_weights if isinstance(raw_weights, dict) else {}
        backends = [str(b).lower() for b in (resources.get("backends") or [])]
        runtime = str(resources.get("runtime") or "")
        recipes = profile.get("recipes") if isinstance(profile.get("recipes"), list) else []
        if not recipes:
            recipes = [
                {
                    "id": f"{mid}-baseline",
                    "label": f"默认 {runtime or '未指定'} 基线配方（由资源档案派生）",
                    "quant": str(weights.get("quantization") or "未知量化"),
                    "total_gb": float(weights.get("total_gb") or 0.0),
                    "runtime": runtime or "unknown",
                    "parameters": {
                        "note": "由档案 resources 字段派生的基线配方；未单独实测，运行前请在对应后端验证。",
                        "resource_basis": str(resources.get("resource_basis") or "unknown"),
                    },
                    "requires_cuda": "cuda" in backends,
                    "supports_ram_offload": bool(resources.get("supports_offload")),
                    "supports_disk_streaming": bool(resources.get("supports_disk_streaming")),
                    "requires_pagefile_gb": float(resources.get("requires_pagefile_gb") or 0.0),
                    "derived_from_resources": True,
                }
            ]
        updates = {
            "runtime_status": runtime_status,
            "runtime_ready": runtime_status == "supported",
            "runtime_adapter": adapter,
            "runtime_note": note,
            "recipes": recipes,
        }
        for key, value in updates.items():
            if profile.get(key) != value:
                profile[key] = value
                changed += 1
        counts[runtime_status] = counts.get(runtime_status, 0) + 1

    doc["runtime_summary"] = {
        "supported": counts.get("supported", 0),
        "research": counts.get("research", 0),
        "unsupported": counts.get("unsupported", 0),
        "note": "仅 runtime_status=supported 的目录/适配模型进入一键部署与测试候选池；research/unsupported 仅作知识档案。",
    }
    profiles = doc.get("profiles") or []
    doc["profile_count"] = len(profiles)
    canonical = json.dumps(
        {"schema_version": doc["schema_version"], "version": doc["version"], "profiles": profiles},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    doc["content_sha256"] = hashlib.sha256(canonical).hexdigest()
    PROFILES.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    hw = json.loads(HARDWARE.read_text(encoding="utf-8"))
    hw["model_db_sha256"] = doc["content_sha256"]
    hw["model_db_version"] = doc["version"]
    hw["runtime_policy"] = {
        "deployable_pool": "runtime_status=supported",
        "research_pool": "runtime_status=research (knowledge only, never one-click deploy)",
        "unsupported_pool": "runtime_status=unsupported (retired / weights removed)",
        "four_tier_distinct": True,
        "non_cuda_video": "暂无已适配的一键方案",
    }
    HARDWARE.write_text(json.dumps(hw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("changed fields:", changed)
    print("runtime:", counts)
    print("profiles:", len(profiles), "sha256:", doc["content_sha256"])


if __name__ == "__main__":
    main()
