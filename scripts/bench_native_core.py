#!/usr/bin/env python3
"""原生扩展（v0.26.3）回归基准：纯 Python 回退 vs C++17 原生扩展对照。

只依赖标准库（pytest 之外不引入第三方包）。基准在同机、同参数下对照两个后端：

* ``python`` — 强制 ``LAH_NATIVE_CORE=python``，走 ``local_ai_hub.native_core``
  纯 Python 参考实现；
* ``native`` — 强制 ``LAH_NATIVE_CORE=native``；若 ``_native_core`` 不可导入，
  结果中标注 ``unavailable``，不报错退出。

覆盖项：

1. ``verify_manifest_files`` 端到端（``security.integrity``）与核心层（native 分发器），
   对象为 ``dist/LocalAIHub`` 真实清单；dist 不存在时回退到临时合成目录并在 JSON 标注。
2. 批量 ``sha256_files``（真实清单文件集合）与单个大文件 ``sha256_file`` 对照 hashlib。
3. ``scanner.scan_local`` 与 ``ModelCatalog.models`` 各筛选条件耗时，判断目录筛选
   是否需要原生加速。

用法示例::

    python scripts/bench_native_core.py --label baseline
    python scripts/bench_native_core.py --runs 9 --out 00_协作/内部审查留档/_native_bench/baseline.json
    python scripts/bench_native_core.py --skip-scan --big-mb 64
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path
from statistics import median
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from local_ai_hub import scanner  # noqa: E402
from local_ai_hub.catalog import ModelCatalog  # noqa: E402
from local_ai_hub.security import integrity  # noqa: E402

MANIFEST_PATH = REPO_ROOT / "src" / "local_ai_hub" / "data" / "integrity_manifest.json"
CATALOG_PATH = REPO_ROOT / "src" / "local_ai_hub" / "data" / "model_catalog.json"
BUNDLE_ROOT = REPO_ROOT / "dist" / "LocalAIHub"
BENCH_DIR = REPO_ROOT / "00_协作" / "内部审查留档" / "_native_bench"

_MB = 1024 * 1024


# ---------------------------------------------------------------------------
# 后端解析
# ---------------------------------------------------------------------------


def _activate(which: str) -> dict[str, Any]:
    """绑定环境变量并重新加载分发器；返回 ``{name, available, kind, module}``。

    分发器在首次解析后缓存后端选择，因此每个后端计时阶段前都要重新激活，
    避免上一个后端残留的环境变量污染对照。
    """

    os.environ["LAH_NATIVE_CORE"] = which
    try:
        dispatcher = importlib.import_module("local_ai_hub.native")
    except ImportError:
        return {"name": which, "available": False, "kind": "unavailable", "module": None}
    importlib.reload(dispatcher)
    try:
        active = dispatcher.backend()
    except ImportError:
        return {"name": which, "available": False, "kind": "unavailable", "module": None}
    if which == "native" and active != "native":
        return {"name": "native", "available": False, "kind": "unavailable", "module": None}
    return {"name": which, "available": True, "kind": active, "module": dispatcher}


# ---------------------------------------------------------------------------
# 计时与统计
# ---------------------------------------------------------------------------


def _time_runs(fn: Any, runs: int, warmup: int = 1) -> dict[str, Any]:
    samples: list[float] = []
    for _ in range(warmup):
        fn()
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    if not samples:
        return {"runs_ms": [], "median_ms": 0.0, "min_ms": 0.0, "mean_ms": 0.0, "count": 0}
    return {
        "runs_ms": [round(x, 3) for x in samples],
        "median_ms": round(median(samples), 3),
        "min_ms": round(min(samples), 3),
        "mean_ms": round(sum(samples) / len(samples), 3),
        "count": len(samples),
    }


def _mb_per_second(bytes_count: int, median_ms: float) -> float:
    if median_ms <= 0:
        return 0.0
    return round(bytes_count / (median_ms / 1000.0) / 1e6, 1)


# ---------------------------------------------------------------------------
# 清单 / 合成数据准备
# ---------------------------------------------------------------------------


def _build_synthetic_bundle(tmp_dir: Path) -> tuple[dict[str, str], Path]:
    """dist 缺失时生成小体积合成清单（16 个 1 MiB 占位文件）。"""

    root = tmp_dir / "synthetic_bundle"
    root.mkdir(parents=True, exist_ok=True)
    payload = bytes((i % 251) for i in range(_MB))
    files: dict[str, str] = {}
    for idx in range(16):
        rel = f"part-{idx:02d}.bin"
        (root / rel).write_bytes(payload)
        files[rel] = hashlib.sha256(payload).hexdigest()
    return files, root


def _load_manifest_targets() -> dict[str, Any]:
    if MANIFEST_PATH.is_file() and BUNDLE_ROOT.is_dir():
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        files = manifest.get("files") or {}
        root = BUNDLE_ROOT
        source = "dist"
        rels = list(files.keys())
        expected = [files[k] for k in rels]
    else:
        tmp_dir = Path(tempfile.mkdtemp(prefix="lah_bench_"))
        files, root = _build_synthetic_bundle(tmp_dir)
        rels = list(files.keys())
        expected = [files[k] for k in rels]
        source = "synthetic"
        manifest = {"files": files}

    paths = [root / rel for rel in rels]
    existing = [p for p in paths if p.is_file()]
    existing_expected = [exp for p, exp in zip(paths, expected, strict=False) if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in existing)
    return {
        "manifest": manifest,
        "root": root,
        "rels": rels,
        "expected": expected,
        "paths": paths,
        "existing": existing,
        "existing_expected": existing_expected,
        "total_bytes": total_bytes,
        "source": source,
    }


def _hashlib_reference(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_MB)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# 各基准项
# ---------------------------------------------------------------------------


def bench_verify(targets: dict[str, Any], backends: dict[str, dict[str, Any]], runs: int) -> dict[str, Any]:
    root = targets["root"]
    rels = targets["rels"]
    expected = targets["expected"]
    total_bytes = targets["total_bytes"]

    result: dict[str, Any] = {
        "items": len(rels),
        "bytes": total_bytes,
        "mb": round(total_bytes / 1e6, 2),
        "source": targets["source"],
        "end_to_end_integrity": None,
        "core": {},
    }

    # 端到端：现有 security.integrity（含 _safe_join / is_file / sha256 全流程）。
    def run_e2e() -> list[str]:
        return integrity.verify_manifest_files(targets["manifest"], root)

    cold = time.perf_counter()
    e2e_mismatch = run_e2e()
    cold_ms = round((time.perf_counter() - cold) * 1000.0, 3)
    e2e = _time_runs(run_e2e, runs)
    e2e["cold_start_ms"] = cold_ms
    e2e["mismatches"] = len(e2e_mismatch)
    e2e["mb_per_s"] = _mb_per_second(total_bytes, e2e["median_ms"])
    result["end_to_end_integrity"] = e2e

    # 核心层：native 分发器（python 后端为 native_core 参考实现）。
    for name in backends:
        backend = _activate(name)
        if not backend["available"]:
            result["core"][name] = {"status": "unavailable"}
            continue

        def run_core(backend: dict[str, Any] = backend) -> list[str]:
            return backend["module"].verify_manifest_files(root, rels, expected)

        cold = time.perf_counter()
        core_mismatch = run_core()
        cold_ms = round((time.perf_counter() - cold) * 1000.0, 3)
        core = _time_runs(run_core, runs)
        core["cold_start_ms"] = cold_ms
        core["mismatches"] = len(core_mismatch)
        core["mb_per_s"] = _mb_per_second(total_bytes, core["median_ms"])
        result["core"][name] = core

    return result


def bench_sha256_files(targets: dict[str, Any], backends: dict[str, Any], runs: int) -> dict[str, Any]:
    paths = targets["existing"]
    expected = targets["existing_expected"]
    total_bytes = targets["total_bytes"]
    result: dict[str, Any] = {
        "items": len(paths),
        "bytes": total_bytes,
        "mb": round(total_bytes / 1e6, 2),
        "backends": {},
    }

    for name in backends:
        backend = _activate(name)
        if not backend["available"]:
            result["backends"][name] = {"status": "unavailable"}
            continue

        def run_batch(backend: dict[str, Any] = backend) -> list[str | None]:
            return backend["module"].sha256_files(paths)

        digest = run_batch()  # 正确性交叉核对（不计入计时）
        stats = _time_runs(run_batch, runs)
        stats["mb_per_s"] = _mb_per_second(total_bytes, stats["median_ms"])
        stats["digest_match"] = all(h == e.lower() for h, e in zip(digest, expected, strict=False))
        result["backends"][name] = stats

    return result


def bench_sha256_single(big_mb: int, backends: dict[str, Any], runs: int) -> dict[str, Any]:
    if big_mb <= 0:
        return {"status": "skipped", "bytes": 0, "mb": 0.0, "backends": {}}

    tmp_dir = Path(tempfile.mkdtemp(prefix="lah_bench_big_"))
    try:
        big_file = tmp_dir / f"big_{big_mb}mb.bin"
        payload = bytes((i % 251) for i in range(_MB))
        written = 0
        with big_file.open("wb") as handle:
            for _ in range(big_mb):
                handle.write(payload)
                written += len(payload)

        result: dict[str, Any] = {
            "file": big_file.name,
            "bytes": written,
            "mb": round(written / 1e6, 2),
            "backends": {},
        }

        # hashlib 参考基线（单线程）。
        def run_hashlib() -> str:
            return _hashlib_reference(big_file)

        reference_digest = run_hashlib()
        hashlib_stats = _time_runs(run_hashlib, runs)
        hashlib_stats["mb_per_s"] = _mb_per_second(written, hashlib_stats["median_ms"])
        result["backends"]["hashlib"] = hashlib_stats

        for name in backends:
            backend = _activate(name)
            if not backend["available"]:
                result["backends"][name] = {"status": "unavailable"}
                continue

            def run_single(backend: dict[str, Any] = backend) -> str:
                return backend["module"].sha256_file(str(big_file))

            digest = run_single()  # 正确性交叉核对（不计入计时）
            stats = _time_runs(run_single, runs)
            stats["mb_per_s"] = _mb_per_second(written, stats["median_ms"])
            stats["digest_match"] = digest == reference_digest
            result["backends"][name] = stats

        return result
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def bench_scanner(runs: int) -> dict[str, Any]:
    def run_scan() -> dict[str, Any]:
        return scanner.scan_local(max_seconds=15)

    scan = _time_runs(run_scan, runs, warmup=1)
    last = run_scan()
    scan["items"] = last["count"]
    scan["roots"] = len(last["roots"])
    scan["truncated"] = bool(last.get("truncated"))
    return scan


def bench_catalog(catalog_runs: int) -> dict[str, Any]:
    catalog = ModelCatalog(CATALOG_PATH)
    queries = {
        "all": {},
        "query": {"query": "qwen video"},
        "category": {"category": "video"},
        "runtime": {"runtime": "comfyui"},
        "tier": {"tier": "balanced"},
    }
    result: dict[str, Any] = {"catalog_runs": catalog_runs, "queries": {}}
    for label, kwargs in queries.items():
        t0 = time.perf_counter()
        count = 0
        for _ in range(catalog_runs):
            count = len(catalog.models(**kwargs))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result["queries"][label] = {
            "count": count,
            "ms_per_call": round(elapsed_ms / catalog_runs, 4),
            "total_ms": round(elapsed_ms, 3),
        }
    return result


# ---------------------------------------------------------------------------
# 汇总 / 输出
# ---------------------------------------------------------------------------


def _speedup(primary: dict[str, Any], comparison: dict[str, Any]) -> float | None:
    if not primary.get("available") or not comparison.get("available"):
        return None
    if comparison["median_ms"] <= 0:
        return None
    return round(primary["median_ms"] / comparison["median_ms"], 3)


def _print_table(report: dict[str, Any]) -> None:
    print(f"\n=== 原生扩展基准（{report['label']}） ===")
    print(f"Python {platform.python_version()}  后端状态: {report['backend_status']}")

    verify = report["verify"]
    print(f"\n[1] verify_manifest_files（items={verify['items']}, {verify['mb']:.1f} MB, source={verify['source']}）")
    e2e = verify["end_to_end_integrity"]
    print(
        f"  端到端 integrity : median {e2e['median_ms']:.2f} ms  min {e2e['min_ms']:.2f} ms  "
        f"cold {e2e['cold_start_ms']:.2f} ms  {e2e['mb_per_s']:.1f} MB/s  mismatches={e2e['mismatches']}"
    )
    for name, core in verify["core"].items():
        if core.get("status") == "unavailable":
            print(f"  核心层 {name:<8}: unavailable")
            continue
        print(
            f"  核心层 {name:<8}: median {core['median_ms']:.2f} ms  min {core['min_ms']:.2f} ms  "
            f"cold {core['cold_start_ms']:.2f} ms  {core['mb_per_s']:.1f} MB/s  mismatches={core['mismatches']}"
        )

    batch = report["sha256_files"]
    print(f"\n[2] 批量 sha256_files（items={batch['items']}, {batch['mb']:.1f} MB）")
    for name, stats in batch["backends"].items():
        if stats.get("status") == "unavailable":
            print(f"  {name:<10}: unavailable")
            continue
        print(
            f"  {name:<10}: median {stats['median_ms']:.2f} ms  min {stats['min_ms']:.2f} ms  {stats['mb_per_s']:.1f} MB/s"
        )

    single = report["sha256_single"]
    if single.get("status") != "skipped":
        print(f"\n[3] 单文件 sha256_file（{single['mb']:.1f} MB）")
        for name, stats in single["backends"].items():
            if stats.get("status") == "unavailable":
                print(f"  {name:<10}: unavailable")
                continue
            print(
                f"  {name:<10}: median {stats['median_ms']:.2f} ms  min {stats['min_ms']:.2f} ms  {stats['mb_per_s']:.1f} MB/s"
            )

    scan = report.get("scanner")
    if scan:
        print(
            f"\n[4] scanner.scan_local（items={scan['items']}, roots={scan['roots']}, truncated={scan['truncated']}）"
        )
        print(f"  median {scan['median_ms']:.2f} ms  min {scan['min_ms']:.2f} ms")

    catalog = report.get("catalog")
    if catalog:
        print(f"\n[5] ModelCatalog.models（{catalog['catalog_runs']} 次/条件）")
        for label, stats in catalog["queries"].items():
            print(f"  {label:<10}: {stats['ms_per_call']:.4f} ms/call  count={stats['count']}")

    speedups = report.get("speedups") or {}
    if speedups:
        print("\n加速比（python / native，>1 表示原生更快）:")
        for label, value in speedups.items():
            print(f"  {label:<18}: {value}")

    print(f"\n总耗时 {report['elapsed_s']:.1f} s  结果: {report['out_path']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="原生扩展回归基准（纯 Python vs 原生）")
    parser.add_argument("--runs", type=int, default=9, help="热态重复次数（默认 9）")
    parser.add_argument("--catalog-runs", type=int, default=300, help="目录筛选条件重复次数（默认 300）")
    parser.add_argument("--big-mb", type=int, default=64, help="单文件大文件大小（MB，0 跳过；默认 64）")
    parser.add_argument("--label", default="baseline", help="结果标签（默认 baseline）")
    parser.add_argument("--out", default=str(BENCH_DIR / "baseline.json"), help="JSON 输出路径")
    parser.add_argument("--skip-scan", action="store_true", help="跳过 scanner / 目录筛选基准")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    BENCH_DIR.mkdir(parents=True, exist_ok=True)

    backends = {
        "python": _activate("python"),
        "native": _activate("native"),
    }

    targets = _load_manifest_targets()

    report: dict[str, Any] = {
        "label": args.label,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "backend_status": {
            name: (
                "native" if b["available"] and b["kind"] == "native" else "python" if b["available"] else "unavailable"
            )
            for name, b in backends.items()
        },
        "verify": bench_verify(targets, backends, args.runs),
        "sha256_files": bench_sha256_files(targets, backends, args.runs),
        "sha256_single": bench_sha256_single(args.big_mb, backends, args.runs),
        "scanner": None,
        "catalog": None,
        "speedups": {},
        "elapsed_s": 0.0,
        "out_path": str(Path(args.out).resolve()),
    }

    if not args.skip_scan:
        report["scanner"] = bench_scanner(min(args.runs, 5))
        report["catalog"] = bench_catalog(args.catalog_runs)

    # 加速比：python 中位数 / native 中位数（仅在 native 可用时）。
    py = report["verify"]["core"].get("python", {})
    na = report["verify"]["core"].get("native", {})
    if py.get("median_ms") and na.get("median_ms"):
        report["speedups"]["verify_core"] = round(py["median_ms"] / na["median_ms"], 3)
    py_batch = report["sha256_files"]["backends"].get("python", {})
    na_batch = report["sha256_files"]["backends"].get("native", {})
    if py_batch.get("median_ms") and na_batch.get("median_ms"):
        report["speedups"]["sha256_files"] = round(py_batch["median_ms"] / na_batch["median_ms"], 3)
    py_single = report["sha256_single"].get("backends", {}).get("python", {})
    na_single = report["sha256_single"].get("backends", {}).get("native", {})
    if py_single.get("median_ms") and na_single.get("median_ms"):
        report["speedups"]["sha256_single"] = round(py_single["median_ms"] / na_single["median_ms"], 3)

    report["elapsed_s"] = round(time.perf_counter() - started, 2)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    _print_table(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
