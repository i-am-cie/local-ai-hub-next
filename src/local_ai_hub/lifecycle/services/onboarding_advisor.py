"""Deterministic onboarding planning logic (v0.11 advisor).

Pure logic module: no file IO, no engine / store access, no network. Every
method operates on plain dicts from the curated guide so the rules are easy
to unit-test in isolation.
"""

from __future__ import annotations

import copy
from typing import Any

#: Legacy route id -> purpose ids it maps onto (see guide ``purposes``).
ROUTE_PURPOSES: dict[str, list[str]] = {
    "drama": ["drama"],
    "text-coding": ["text_code"],
    "media": ["image", "video"],
    "light": ["light"],
    "custom": [],
}

#: Catalog runtime id -> tool id used by the dependency checklist.
RUNTIME_TOOL_MAP: dict[str, str] = {
    "ollama": "ollama",
    "comfyui": "comfyui",
    "llama_cpp": "llama_cpp",
    "llama.cpp": "llama_cpp",
    "python": "python",
    "venv": "venv",
}

FIT_RANK = {"ideal": 0, "good": 1, "extreme": 2, "tight": 3, "insufficient": 4}


class OnboardingAdvisor:
    """Resolve purposes, tiers, catalog ranking and dependency items."""

    def __init__(self, guide: dict[str, Any]):
        self._guide = guide or {}

    # ------------------------------------------------------------------ purposes
    def purpose_defs(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._guide.get("purposes") or [])

    def purpose_ids(self) -> list[str]:
        return [str(p.get("id")) for p in self.purpose_defs() if p.get("id")]

    def purpose_def(self, pid: str) -> dict[str, Any] | None:
        for purpose in self.purpose_defs():
            if str(purpose.get("id")) == str(pid):
                return purpose
        return None

    # -------------------------------------------------------------------- routes
    def route_ids(self) -> list[str]:
        return [str(r.get("id")) for r in self._guide.get("routes") or [] if r.get("id")]

    def route_def(self, rid: str) -> dict[str, Any] | None:
        for route in self._guide.get("routes") or []:
            if str(route.get("id")) == str(rid):
                return route
        return None

    def purposes_for_route(self, route_id: str) -> list[str]:
        return list(ROUTE_PURPOSES.get(str(route_id), []))

    def components_for(
        self,
        purpose_ids: list[str],
        *,
        legacy_route_id: str = "",
    ) -> list[dict[str, Any]]:
        """Merge components of the selected purposes (dedup by component id).

        A component required by any purpose stays required; ``purpose_ids``
        records which purposes reference it. ``legacy_route_id == "custom"``
        returns the legacy custom route components instead.
        """

        if legacy_route_id == "custom":
            route = self.route_def("custom")
            comps: list[dict[str, Any]] = []
            for comp in (route or {}).get("components") or []:
                item = copy.deepcopy(comp)
                item["purpose_ids"] = []
                comps.append(item)
            return comps

        merged: dict[str, dict[str, Any]] = {}
        for pid in purpose_ids or []:
            purpose = self.purpose_def(pid)
            if purpose is None:
                continue
            for comp in purpose.get("components") or []:
                cid = str(comp.get("id"))
                if cid not in merged:
                    item = copy.deepcopy(comp)
                    item["purpose_ids"] = [pid]
                    merged[cid] = item
                else:
                    existing = merged[cid]
                    existing["required"] = bool(existing.get("required")) or bool(comp.get("required"))
                    if pid not in existing["purpose_ids"]:
                        existing["purpose_ids"].append(pid)
        return list(merged.values())

    def entries_for(self, purpose_ids: list[str]) -> list[dict[str, Any]]:
        """Next-step entries for the selected purposes, deduped by entry key."""

        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for pid in purpose_ids or []:
            purpose = self.purpose_def(pid)
            entry = (purpose or {}).get("entry") or {}
            key = str(entry.get("key") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "key": key,
                    "label": str(entry.get("label") or key),
                    "page": key,
                    "reason": "",
                }
            )
        return entries

    def tool_ids_for(self, purpose_ids: list[str], *, runtime_tools: list[str]) -> list[str]:
        """Required tool ids: purpose tools first, then runtime-derived tools, deduped."""

        ordered: list[str] = []
        for pid in purpose_ids or []:
            purpose = self.purpose_def(pid)
            for tool_id in purpose.get("tools") or []:
                tid = str(tool_id)
                if tid and tid not in ordered:
                    ordered.append(tid)
        for tool_id in runtime_tools or []:
            tid = str(tool_id)
            if tid and tid not in ordered:
                ordered.append(tid)
        return ordered

    # --------------------------------------------------------------------- tiers
    def tier_defs(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._guide.get("tiers") or [])

    def tier_ids(self) -> list[str]:
        return [str(t.get("id")) for t in self.tier_defs() if t.get("id")]

    def tier_def(self, tid: str) -> dict[str, Any] | None:
        for tier in self.tier_defs():
            if str(tier.get("id")) == str(tid):
                return tier
        return None

    def recommended_tier(self, hw: dict[str, Any]) -> dict[str, Any]:
        """Pick the default tier from hardware snapshot data.

        v0.21.0: when the hardware snapshot carries the database-driven
        ``personalized`` recommendation, map its capacity band/backend to the
        onboarding tier vocabulary.  The legacy CUDA/VRAM rules remain as a
        fallback for callers that only pass ``has_cuda`` / ``vram_total_gb``.
        """

        personalized = hw.get("personalized")
        if isinstance(personalized, dict) and personalized.get("tier"):
            from local_ai_hub.personalized import onboarding_tier_from_advice

            mapped = onboarding_tier_from_advice(personalized)
            if mapped.get("name") != "极致榨干":
                return mapped
            # Onboarding's "max" tier means "download everything"; only map
            # 32GB+ / server-class cards there so 24GB users stay "high".
            band = str((personalized.get("tier") or {}).get("band") or "")
            if band in {"32gb", "48gb", "96gb"}:
                return mapped
            return {
                "id": "high",
                "name": "高性能",
                "reason": mapped["reason"],
            }

        has_cuda = bool(hw.get("has_cuda"))
        vram = float(hw.get("vram_total_gb") or 0.0)
        ram = float(hw.get("ram_total_gb") or 0.0)
        numbers = f"显存 {vram:.1f} GB / 内存 {ram:.1f} GB"

        if not has_cuda or vram <= 0:
            return {
                "id": "light",
                "name": "轻量省资源",
                "reason": f"未检测到可用 CUDA GPU，推荐先用轻量省资源档（{numbers}）。",
            }
        if vram >= 16:
            return {
                "id": "high",
                "name": "高性能",
                "reason": f"显存充裕（{numbers}），可优先选用高质量模型。",
            }
        if vram >= 7.5:
            return {
                "id": "balanced",
                "name": "均衡推荐",
                "reason": f"显存中等（{numbers}），画质与速度按均衡档推荐。",
            }
        return {
            "id": "light",
            "name": "轻量省资源",
            "reason": f"显存不足 8GB（{numbers}），建议先用轻量省资源档。",
        }

    def effective_tier(self, state_tier: str, tier_auto: bool, hw: dict[str, Any]) -> str:
        recommended = self.recommended_tier(hw)
        if tier_auto or not str(state_tier or "").strip():
            return recommended["id"]
        if self.tier_def(state_tier) is not None:
            return str(state_tier)
        return recommended["id"]

    # ------------------------------------------------------------- catalog rank
    def rank_catalog_options(self, options: list[dict[str, Any]], tier_id: str) -> list[dict[str, Any]]:
        """Rank catalog options for the selected tier; unusable options sink to the end."""

        tier = self.tier_def(tier_id)
        policy = (tier or {}).get("policy") or {}
        prefer = str(policy.get("prefer") or "balanced")

        # reuse tier: no catalog download at all.
        if prefer == "reuse":
            return []

        usable = [o for o in options if o.get("usable")]
        unusable = [o for o in options if not o.get("usable")]

        def fit_rank(item: dict[str, Any]) -> int:
            return FIT_RANK.get(str(item.get("fit") or ""), FIT_RANK["insufficient"])

        if prefer == "compact":
            max_size = policy.get("max_size_gb")
            small = [o for o in usable if max_size is None or float(o.get("size_gb") or 0.0) <= float(max_size)]
            rest = [o for o in usable if o not in small]
            small.sort(
                key=lambda o: (
                    fit_rank(o),
                    -(float(o.get("score") or 0.0) / (1.0 + 0.02 * float(o.get("size_gb") or 0.0))),
                )
            )
            rest.sort(key=lambda o: float(o.get("size_gb") or 0.0))
            usable = small + rest
        elif prefer == "quality":
            strong = [o for o in usable if str(o.get("fit")) != "tight"]
            weak = [o for o in usable if o not in strong]
            strong.sort(
                key=lambda o: (
                    -(
                        float(o.get("quality_score") or 0.0) * 0.75
                        + float(o.get("speed_score") or 0.0) * 0.15
                        + float(o.get("score") or 0.0) * 0.1
                    )
                )
            )
            weak.sort(key=lambda o: float(o.get("size_gb") or 0.0))
            usable = strong + weak
        elif prefer == "max":
            usable.sort(
                key=lambda o: (
                    -float(o.get("quality_score") or 0.0),
                    float(o.get("size_gb") or 0.0),
                    -float(o.get("score") or 0.0),
                )
            )
        else:  # balanced
            usable.sort(
                key=lambda o: (
                    fit_rank(o),
                    -float(o.get("score") or 0.0),
                    -float(o.get("quality_score") or 0.0),
                    float(o.get("size_gb") or 0.0),
                )
            )

        # Keep at most two infeasible options as "above hardware" placeholders.
        unusable.sort(key=lambda o: -float(o.get("score") or 0.0))
        return usable + unusable[:2]

    def pick_default(
        self, local_options: list[dict[str, Any]], catalog_options: list[dict[str, Any]], tier_id: str
    ) -> dict[str, Any] | None:
        """Local installed assets always win; otherwise the top ranked catalog model."""

        if local_options:
            return local_options[0]
        tier = self.tier_def(tier_id)
        policy = (tier or {}).get("policy") or {}
        if policy.get("allow_download") is False:
            return None
        ranked = self.rank_catalog_options(catalog_options, tier_id)
        return ranked[0] if ranked else None

    def options_view(self, ranked: list[dict[str, Any]], selected_key: str | None) -> list[dict[str, Any]]:
        """Trim the displayed option list and attach alternatives for each entry."""

        view: list[dict[str, Any]] = []
        for option in ranked[:6]:
            alternatives = []
            for alt in ranked:
                if str(alt.get("key")) == str(selected_key):
                    continue
                alternatives.append(
                    {
                        "key": alt.get("key"),
                        "name": alt.get("name") or alt.get("label"),
                        "size_gb": alt.get("size_gb"),
                        "fit": alt.get("fit"),
                        "fit_label": alt.get("fit_label"),
                        "compatibility": alt.get("compatibility") or ("local" if alt.get("kind") == "local" else None),
                        "note": alt.get("description") or "",
                    }
                )
                if len(alternatives) >= 3:
                    break
            item = dict(option)
            item["alternatives"] = alternatives
            view.append(item)
        return view

    # ------------------------------------------------------------- dependencies
    @staticmethod
    def _runtime_tool(model: dict[str, Any]) -> str | None:
        runtime = str(model.get("runtime") or "")
        if runtime in RUNTIME_TOOL_MAP:
            return RUNTIME_TOOL_MAP[runtime]
        runtimes = model.get("runtimes") or []
        for candidate in runtimes:
            if str(candidate) in RUNTIME_TOOL_MAP:
                return RUNTIME_TOOL_MAP[str(candidate)]
        return None

    @staticmethod
    def _python_requirement(model: dict[str, Any]) -> str:
        try:
            from local_ai_hub.lifecycle.core.catalog import python_constraints
        except Exception:  # noqa: BLE001 - pure fallback when catalog helper missing
            return ""
        constraints = python_constraints(model)
        parts: list[str] = []
        if constraints.min_version is not None:
            parts.append(f"Python >= {constraints.min_version[0]}.{constraints.min_version[1]}")
        if constraints.max_version is not None:
            parts.append(f"Python <= {constraints.max_version[0]}.{constraints.max_version[1]}")
        if constraints.supported_pythons:
            labels = " / ".join(f"{v[0]}.{v[1]}" for v in constraints.supported_pythons)
            parts.append(f"支持 {labels}")
        return "；".join(parts)

    @staticmethod
    def _needs_git(model: dict[str, Any]) -> bool:
        deploy = model.get("deploy") or {}
        for spec in deploy.values():
            if isinstance(spec, dict) and (spec.get("repo") or spec.get("git") or spec.get("entry")):
                return True
        return False

    def dependency_items(
        self,
        selected_catalog_models: list[dict[str, Any]],
        detected_tools: list[dict[str, Any]],
        purposes: list[str],
    ) -> list[dict[str, Any]]:
        """Build the runtime / Python / git / CUDA / node dependency checklist."""

        tool_status = {
            str(t.get("id")): str(t.get("status") or "unknown") for t in detected_tools if isinstance(t, dict)
        }

        # Aggregate by (kind, id) so shared runtimes appear once.
        buckets: dict[tuple[str, str], dict[str, Any]] = {}

        def ensure(kind: str, dep_id: str, name: str, requirement: str, note: str) -> dict[str, Any]:
            key = (kind, dep_id)
            if key not in buckets:
                buckets[key] = {
                    "id": dep_id,
                    "kind": kind,
                    "name": name,
                    "requirement": requirement,
                    "status": "unknown",
                    "related": [],
                    "note": note,
                }
            return buckets[key]

        for entry in selected_catalog_models or []:
            model = entry.get("model") or {}
            component_id = str(entry.get("component_id") or "")

            tool_id = self._runtime_tool(model)
            if tool_id:
                item = ensure("runtime", tool_id, tool_id, "运行时", "")
                if component_id and component_id not in item["related"]:
                    item["related"].append(component_id)
                status = tool_status.get(tool_id)
                item["status"] = "ready" if status == "ready" else ("missing" if status else "unknown")

            requirement = self._python_requirement(model)
            if requirement:
                item = ensure("python", "python", "Python", requirement, "")
                if component_id and component_id not in item["related"]:
                    item["related"].append(component_id)
                status = tool_status.get("python")
                item["status"] = "ready" if status == "ready" else ("missing" if status else "unknown")

            if self._needs_git(model):
                item = ensure("git", "git", "Git", "克隆源码型模型仓库", "")
                if component_id and component_id not in item["related"]:
                    item["related"].append(component_id)
                status = tool_status.get("git")
                item["status"] = "ready" if status == "ready" else ("missing" if status else "unknown")

            min_vram = float(model.get("min_vram_gb") or 0.0)
            if min_vram > 0 and tool_status.get("cuda") != "ready":
                item = ensure("cuda", "cuda", "CUDA 驱动", "GPU 推理所需驱动", "")
                if component_id and component_id not in item["related"]:
                    item["related"].append(component_id)
                item["status"] = "missing" if tool_status.get("cuda") else "unknown"

        return list(buckets.values())

    # --------------------------------------------------------------- fix hints
    def suggest_fix(self, error: str | None, hint: str = "") -> str:
        """Map a deployment error to a concise Chinese repair suggestion."""

        text = f"{error or ''} {hint or ''}".lower()
        if not text.strip():
            return ""
        if "no module named" in text:
            return "缺少 Python 依赖：点击重试会重装依赖 / 重建虚拟环境；如仍失败请检查 Python 版本。"
        if any(token in text for token in ("timeout", "timed out", "连接", "网络", "connection", "network", "超时")):
            return "网络超时或连接失败：建议更换镜像 / 代理后重试。"
        if any(token in text for token in ("磁盘", "no space", "disk", "空间不足")):
            return "磁盘空间不足：请清理目标盘空间后重试。"
        if any(token in text for token in ("显存", "out of memory", "cuda", "oom")):
            return "显存不足：可降低模型档位、关闭占用显存的程序后重试。"
        return "部署失败：请查看日志后重试，或切换到其它推荐模型。"
