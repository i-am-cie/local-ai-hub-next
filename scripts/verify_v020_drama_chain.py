"""v0.20.0 real-machine drama chain check: discover -> start -> bind -> validate -> trial -> stop.

Runs against the local ComfyUI portable install with an isolated temporary data
directory (``LAH_DATA_DIR``) so the user's real bindings/projects are untouched.
The live trial submits only a 64x64 core-node ``EmptyImage -> SaveImage`` graph
(no model load), waits for history completion, then removes its own output file.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

LOG: list[str] = []


def log(message: str) -> None:
    print(message, flush=True)
    LOG.append(message)


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.8)
        return sock.connect_ex((host, port)) == 0


def main() -> int:
    data_dir = Path(tempfile.mkdtemp(prefix="lah_v020_chain_data_"))
    os.environ["LAH_DATA_DIR"] = str(data_dir)
    os.environ.pop("LAH_DISABLE_NETWORK", None)

    from local_ai_hub.drama import workflow_graph
    from local_ai_hub.lifecycle.container import AppContainer

    container = AppContainer()
    ok = True
    endpoint = ""
    root: Path | None = None
    try:
        # 1) Discovery
        status = container.workbench.comfyui_status()
        root = Path(str(status.get("root") or "")) if status.get("root") else None
        entries = status.get("workflow_entries") or []
        origins: dict[str, int] = {}
        for entry in entries:
            origins[entry["origin"]] = origins.get(entry["origin"], 0) + 1
        log(
            f"[discover] installed={status.get('installed')} running={status.get('running')} "
            f"root={status.get('root')} workflows={len(entries)} models={status.get('model_count')}"
        )
        log(f"[discover] origins={origins}")
        if not status.get("installed") or root is None:
            log("[fail] ComfyUI 未发现")
            return 1

        # 2) Start owned ComfyUI
        log("[start] enter_comfyui(wait_seconds=240) ...")
        started = container.workbench.enter_comfyui(wait_seconds=240)
        endpoint = str(started.get("endpoint") or started.get("url") or "")
        log(f"[start] endpoint={endpoint} pid={started.get('pid')} owned={started.get('owned')}")
        if not endpoint:
            log("[fail] 未获得 ComfyUI endpoint")
            return 1
        with urllib.request.urlopen(endpoint + "/system_stats", timeout=8) as resp:
            stats = json.loads(resp.read().decode("utf-8", errors="replace"))
        log(f"[live] /system_stats ok comfyui_version={stats.get('system', {}).get('comfyui_version')}")

        # 3) Bind discovered workflows to stages, validate with dry-run
        def _bind(stage: str, needle: str, *, expect_valid: bool) -> None:
            nonlocal ok
            entry = next((e for e in entries if needle in str(e.get("rel") or "")), None)
            if entry is None:
                log(f"[bind:{stage}] SKIP 未找到发现项：{needle}")
                ok = False
                return
            ref = {"path": str(entry.get("path") or entry["rel"]), "origin": str(entry.get("origin") or "user")}
            container.drama.bind_workflow(stage, ref, name=str(entry["rel"]))
            report = container.drama.validate_workflow_ref(stage, ref)
            caps = container.drama.providers.capabilities()
            cap = caps.get(stage if stage != "keyframe" else "image") or {}
            log(
                f"[bind:{stage}] {entry['rel']} ({entry['origin']}) | valid={report.get('valid')} "
                f"nodes={report.get('graph_nodes')} errors={report.get('errors')} "
                f"missing={report.get('missing_models')} placeholders={report.get('placeholders')}"
            )
            if report.get("boundary"):
                log(f"[bind:{stage}] boundary={report.get('boundary')}")
            log(
                f"[cap:{stage}] available={cap.get('available')} provider={cap.get('provider')} "
                f"detail={cap.get('detail')}"
            )
            if bool(report.get("valid")) != expect_valid:
                log(f"[fail] {stage} valid 预期 {expect_valid} 实际 {report.get('valid')}")
                ok = False

        # Flat user workflow converts to an executable keyframe/whitebox API graph.
        _bind("keyframe", "扁平版_世界混乱疯癫_重制_资产出图8组.json", expect_valid=True)
        _bind("whitebox", "扁平版_世界混乱疯癫_重制_资产出图8组.json", expect_valid=True)
        # H3 custom-node example has inline subgraph nodes → binding works, validation reports boundary honestly.
        _bind("video", "H3-Motion-Context v0.8 fl2va.json", expect_valid=False)
        # Blueprint expands to API graph; default 3B weight missing locally → validation reports missing model honestly.
        _bind("upscale", "Upscale Video (SeedVR2 3B Int8).json", expect_valid=False)
        log(f"[bindings] persisted={json.dumps(container.drama.list_workflow_bindings(), ensure_ascii=False)}")

        container.drama.unbind_workflow("keyframe")
        container.drama.unbind_workflow("whitebox")
        container.drama.unbind_workflow("video")
        container.drama.unbind_workflow("upscale")
        caps2 = container.drama.providers.capabilities()
        for kind in ("image", "whitebox", "video", "upscale"):
            cap = caps2.get(kind) or {}
            pack = cap.get("provider")
            log(f"[cap-final:{kind}] available={cap.get('available')} provider={pack} detail={cap.get('detail')}")

        # 4) Live trial: minimal core-node graph that needs no model checkpoint.
        minimal = {
            "1": {"class_type": "EmptyImage", "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0}},
            "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "lah-v020-trial", "images": ["1", 0]}},
        }
        trial = workflow_graph.trial_run(endpoint, minimal, timeout=15)
        log(
            f"[trial] mode={trial.get('mode')} submitted={trial.get('submitted')} "
            f"completed={trial.get('completed')} prompt_id={trial.get('prompt_id')} "
            f"node_errors={json.dumps(trial.get('node_errors'), ensure_ascii=False)[:300]} "
            f"boundary={trial.get('boundary')}"
        )
        if not (trial.get("submitted") and trial.get("completed")):
            ok = False
            log("[fail] 最小核心节点工作流未通过实时试运行")
        # Remove only the output produced by this trial prefix.
        output_dir = root / "output"
        if output_dir.is_dir():
            for generated in output_dir.glob("lah-v020-trial*"):
                with contextlib.suppress(OSError):
                    generated.unlink()
        # 5) Dry-run validation report for one built-in pack (no model load).
        pack = container.drama.providers._pack_for("image", None) or {}
        graph, dry = workflow_graph.resolve_pack_graph(pack, root, models_dir=root / "models")
        log(
            f"[dry-run:builtin-image] pack={pack.get('id') if pack else None} nodes={len(graph)} valid={dry.get('valid')} errors={dry.get('errors')}"
        )
    except Exception as exc:  # noqa: BLE001 - verification script should always attempt cleanup
        ok = False
        log(f"[error] {type(exc).__name__}: {exc}")
    finally:
        if endpoint:
            try:
                stopped = container.workbench.stop_comfyui()
                log(f"[stop] running={stopped.get('running')} detail={stopped.get('detail')}")
            except Exception as exc:  # noqa: BLE001
                ok = False
                log(f"[stop:error] {exc}")
            time.sleep(1.0)
            try:
                port = int(endpoint.rsplit(":", 1)[-1].split("/")[0])
            except ValueError:
                port = 8188
            log(f"[stop] port_{port}_open={_port_open(port)}")
        shutil.rmtree(data_dir, ignore_errors=True)

    log(f"[result] {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
