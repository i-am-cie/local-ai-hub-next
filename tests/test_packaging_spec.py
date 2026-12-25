"""Offline guard for the PyInstaller onefile spec.

Parsing the spec source (instead of executing it) keeps the test free of any
PyInstaller build: every bundled data source must exist on disk, and the
WebUI static assets must ship inside the frozen EXE.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "LocalAIHub.spec"


def _datas_entries() -> list[tuple[Path, str]]:
    text = SPEC.read_text(encoding="utf-8")
    entries: list[tuple[Path, str]] = []
    # Match (str(PKG / "a" / "b"), "dest") and (ROOT / "skills", "skills") datas tuples.
    pattern = re.compile(r'\(str\((?P<base>PKG|ROOT)(?P<parts>(?:\s*/\s*"[^"]+")+)\),\s*"([^"]+)"')
    for match in pattern.finditer(text):
        base = match.group("base")
        rel_parts = re.findall(r'"([^"]+)"', match.group("parts"))
        dest = match.group(3)
        base_dir = ROOT / "src" / "local_ai_hub" if base == "PKG" else ROOT
        entries.append((base_dir.joinpath(*rel_parts), dest))
    return entries


def test_spec_declares_datas_and_static_assets_ship() -> None:
    entries = _datas_entries()
    assert entries, "LocalAIHub.spec should declare at least one datas entry"

    destinations = [dest for _, dest in entries]
    assert "local_ai_hub/static" in destinations, "WebUI static assets must be bundled"
    assert "local_ai_hub/drama/data" in destinations, "AI 漫剧模板库数据必须随 EXE 打包"
    assert "local_ai_hub/lifecycle/data" in destinations, "生命周期数据必须随 EXE 打包"

    for source, _dest in entries:
        assert source.exists(), f"bundled data source missing: {source}"


def test_bundled_catalog_onboarding_and_workflow_files_present() -> None:
    pkg = ROOT / "src" / "local_ai_hub"
    expected = (
        pkg / "data" / "model_catalog.json",
        pkg / "data" / "tiers.json",
        pkg / "lifecycle" / "data" / "model_catalog.json",
        pkg / "lifecycle" / "data" / "onboarding_guide.json",
        pkg / "lifecycle" / "data" / "workflows" / "checkpoint_txt2img.json",
        pkg / "static" / "index.html",
        pkg / "static" / "vendor" / "swagger-ui-bundle.js",
        pkg / "drama" / "data" / "genres.json",
        pkg / "drama" / "data" / "shot_templates.json",
        pkg / "drama" / "data" / "style_packs.json",
        pkg / "drama" / "data" / "workflow_packs.json",
        pkg / "drama" / "data" / "action_templates.json",
        pkg / "drama" / "data" / "voice_presets.json",
        pkg / "drama" / "data" / "project_templates.json",
    )
    for file_path in expected:
        assert file_path.is_file(), f"bundled asset missing: {file_path}"
