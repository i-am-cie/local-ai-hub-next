"""Catalog-level Python compatibility metadata tests (domain B).

Checks that the shipped catalog parses its ``python_min`` / ``python_max`` /
``supported_pythons`` / ``compat_status`` / ``compat_note`` fields correctly,
and that malformed metadata is rejected by catalog validation. No subprocess,
network or model download is involved.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from local_ai_hub.lifecycle.core.catalog import (
    ModelCatalog,
    check_python_compatible,
    parse_python_version,
    python_constraints,
)

CATALOG = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "local_ai_hub"
    / "lifecycle"
    / "data"
    / "model_catalog.json"
)


@pytest.fixture(scope="module")
def catalog_data() -> dict:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _model(data: dict, model_id: str) -> dict:
    return next(m for m in data["models"] if m.get("id") == model_id)


def _python_spec(model: dict) -> dict:
    return ((model.get("deploy") or {}).get("python")) or {}


# ------------------------------------------------------------------- loading


def test_catalog_has_no_validation_issues(catalog_data: dict) -> None:
    assert ModelCatalog.validate(catalog_data) == []


# ------------------------------------------------------------- TripoSG


def test_triposg_constraints_are_restricted_to_py310(catalog_data: dict) -> None:
    constraints = python_constraints(_model(catalog_data, "triposg"))
    assert constraints.min_version == (3, 9)
    assert constraints.max_version == (3, 10)
    assert constraints.supported_pythons == ((3, 10),)
    assert constraints.compat_status == "restricted"
    assert "numpy" in constraints.compat_note


def test_triposg_rejects_313_and_accepts_310(catalog_data: dict) -> None:
    constraints = python_constraints(_model(catalog_data, "triposg"))
    ok, reason = check_python_compatible((3, 13), constraints)
    assert not ok
    assert "最高支持版本" in reason
    ok, _ = check_python_compatible((3, 10), constraints)
    assert ok


# ---------------------------------------------------------- Hunyuan3D-2


def test_hunyuan3d_constraints_and_extra_package(catalog_data: dict) -> None:
    model = _model(catalog_data, "hunyuan3d-2")
    constraints = python_constraints(model)
    assert constraints.min_version == (3, 10)
    assert constraints.max_version == (3, 12)
    assert constraints.supported_pythons == ((3, 10), (3, 11), (3, 12))
    assert constraints.compat_status == "restricted"
    assert _python_spec(model).get("extra_packages") == ["scikit-image"]


def test_hunyuan3d_rejects_313(catalog_data: dict) -> None:
    constraints = python_constraints(_model(catalog_data, "hunyuan3d-2"))
    ok, reason = check_python_compatible((3, 13), constraints)
    assert not ok
    assert "最高支持版本" in reason
    ok, _ = check_python_compatible((3, 12), constraints)
    assert ok


# --------------------------------------------------------------- TRELLIS


def test_trellis_is_marked_restricted_with_note(catalog_data: dict) -> None:
    constraints = python_constraints(_model(catalog_data, "trellis"))
    assert constraints.compat_status == "restricted"
    assert constraints.compat_note
    # No hard version range declared: TRELLIS fails at dependency compile time,
    # not at interpreter selection.
    assert constraints.min_version is None
    assert constraints.max_version is None


# ---------------------------------------------------------- validation rejects


def _mutated_data(catalog_data: dict, model_id: str, patch: dict) -> dict:
    data = copy.deepcopy(catalog_data)
    spec = _python_spec(_model(data, model_id))
    spec.update(patch)
    return data


def test_validate_rejects_bad_python_min(catalog_data: dict) -> None:
    data = _mutated_data(catalog_data, "trellis", {"python_min": "banana"})
    issues = ModelCatalog.validate(data)
    assert any("python_min must be a version" in issue for issue in issues)


def test_validate_rejects_min_greater_than_max(catalog_data: dict) -> None:
    data = _mutated_data(catalog_data, "trellis", {"python_min": "3.12", "python_max": "3.10"})
    issues = ModelCatalog.validate(data)
    assert any("python_min must be <= python_max" in issue for issue in issues)


def test_validate_rejects_bad_supported_pythons(catalog_data: dict) -> None:
    data = _mutated_data(catalog_data, "trellis", {"supported_pythons": ["not-a-version"]})
    issues = ModelCatalog.validate(data)
    assert any("supported_pythons must be a list of versions" in issue for issue in issues)


def test_validate_rejects_bad_compat_status(catalog_data: dict) -> None:
    data = _mutated_data(catalog_data, "trellis", {"compat_status": "nope"})
    issues = ModelCatalog.validate(data)
    assert any("compat_status must be one of" in issue for issue in issues)


def test_validate_rejects_bad_extra_packages(catalog_data: dict) -> None:
    data = _mutated_data(catalog_data, "hunyuan3d-2", {"extra_packages": "scikit-image"})
    issues = ModelCatalog.validate(data)
    assert any("extra_packages must be a list" in issue for issue in issues)


def test_parse_python_version_helper() -> None:
    assert parse_python_version("3.10.12") == (3, 10)
    assert parse_python_version((3, 11)) == (3, 11)
    assert parse_python_version("??") is None
    assert parse_python_version(None) is None
