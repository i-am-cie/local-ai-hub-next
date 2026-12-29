"""v0.29.5: focused coverage for CLI/admin and safety helper branches."""

from __future__ import annotations

import argparse
import builtins
import ctypes
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_hub import feedback_cli as fc
from local_ai_hub import fsutil, instance
from local_ai_hub.feedback.models import FeedbackError
from local_ai_hub.security import antidebug


def _ns(**kwargs: Any) -> argparse.Namespace:
    return argparse.Namespace(**kwargs)


class _FakeFeedback:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.data_dir = root
        self.submitted: list[dict[str, Any]] = []
        self.updated_llm: list[dict[str, Any]] = []
        self.updated_config: list[dict[str, Any]] = []
        self.unbound = False
        self.health_ok = True
        self.submit_result: dict[str, Any] = {"ticket": "FB-1", "status_label": "已收到", "queued": False}
        self.list_result: dict[str, Any] = {"backend": "local", "total": 1, "items": [], "outbox": []}
        self.record: dict[str, Any] = {}
        self.triage_result: dict[str, Any] = {"total": 1, "kept": 1, "dropped": 0, "duplicate_count": 0, "items": []}
        self.account: dict[str, Any] = {"bound": False}
        self.config: dict[str, Any] = {
            "backend": "local",
            "timeout_seconds": 8,
            "log_lines": 80,
        }
        self.llm: dict[str, Any] = {
            "enabled": False,
            "base_url": "",
            "model": "",
            "api_key_masked": "",
        }

    def list_tickets(self, **kwargs: Any) -> dict[str, Any]:
        return self.list_result

    def get_ticket(self, ticket: str) -> dict[str, Any]:
        return self.record

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "_raise_submit", False):
            raise FeedbackError("bad payload")
        self.submitted.append(payload)
        return self.submit_result

    def triage(self, *, use_llm: bool = False) -> dict[str, Any]:
        return self.triage_result

    def report(self, fmt: str) -> str:
        return f"report:{fmt}"

    def set_status(self, ticket: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return {"ticket": ticket, "status_label": status}

    def remote_health(self) -> dict[str, Any]:
        return {"ok": self.health_ok, "message": "ready" if self.health_ok else "offline"}

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.updated_config.append(patch)
        return {**self.config, **patch}

    def public_config(self) -> dict[str, Any]:
        return dict(self.config)

    def account_status(self) -> dict[str, Any]:
        return dict(self.account)

    def unbind_account(self) -> None:
        self.unbound = True

    def update_llm_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        self.updated_llm.append(patch)
        return {**self.llm, **patch, "api_key_masked": "sk-***" if patch.get("api_key") else ""}

    def llm_config(self) -> dict[str, Any]:
        return dict(self.llm)


def test_feedback_cli_output_handlers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fb = _FakeFeedback(tmp_path)
    fb.list_result = {
        "backend": "local",
        "total": 1,
        "items": [
            {
                "ticket": "FB-1",
                "status": "new",
                "status_label": "待处理",
                "title": "启动失败",
                "type": "bug",
                "type_label": "缺陷",
            }
        ],
        "outbox": [{"outbox_id": "OB-1", "title": "离线暂存", "type": "bug", "type_label": "缺陷"}],
    }
    assert fc._cmd_list(fb, _ns(json=False, status=None, query=None, limit=10)) == 0
    out = capsys.readouterr().out
    assert "FB-1" in out and "待发送暂存" in out
    assert fc._cmd_list(fb, _ns(json=True, status="new", query="启动", limit=5)) == 0
    assert '"items"' in capsys.readouterr().out
    fb.list_result = {"backend": "local", "total": 0, "items": [], "outbox": []}
    assert fc._cmd_list(fb, _ns(json=False, status=None, query=None, limit=10)) == 0
    assert "暂无反馈记录" in capsys.readouterr().out

    fb.record = {
        "ticket": "FB-2",
        "status_label": "已修复",
        "type_label": "缺陷",
        "title": "窗口闪退",
        "description": "启动后关闭",
        "repro_steps": "1. 启动",
        "expected": "正常打开",
        "actual": "闪退",
        "fix_version": "0.29.5",
        "events": [
            {"at": "2026-12-29", "actor": "维护者", "to_status": "fixed"},
            {"at": "2026-12-29", "actor": "系统", "note": "已记录", "kind": "note"},
        ],
    }
    assert fc._cmd_show(fb, _ns(ticket="FB-2", json=False)) == 0
    shown = capsys.readouterr().out
    assert "窗口闪退" in shown and "修复版本" in shown and "处理记录" in shown
    assert fc._cmd_show(fb, _ns(ticket="FB-2", json=True)) == 0
    assert '"description"' in capsys.readouterr().out

    assert fc._cmd_set_status(fb, _ns(ticket="FB-2", status="fixed", note="ok", fix_version="0.29.5", json=False)) == 0
    assert "已更新 FB-2" in capsys.readouterr().out
    assert fc._cmd_set_status(fb, _ns(ticket="FB-2", status="fixed", note=None, fix_version=None, json=True)) == 0
    assert '"status_label"' in capsys.readouterr().out

    fb.account = {"bound": True, "provider_label": "GitHub", "display_name": "tester"}
    assert fc._cmd_account(fb, _ns(json=False)) == 0
    assert "已绑定 GitHub" in capsys.readouterr().out
    assert fc._cmd_account(fb, _ns(json=True)) == 0
    assert '"bound": true' in capsys.readouterr().out
    fb.account = {"bound": False}
    assert fc._cmd_account(fb, _ns(json=False)) == 0
    assert "未绑定账号" in capsys.readouterr().out
    assert fc._cmd_unbind(fb, _ns()) == 0
    assert fb.unbound is True
    assert "已解除账号绑定" in capsys.readouterr().out

    rendered = fc._render_triage_text(
        {"total": 2, "kept": 2, "dropped": 0, "duplicate_count": 0, "items": [{"ticket": "A", "summary": "S"}]}
    )
    assert "Top 待办" in rendered
    assert fc._cmd_triage(fb, _ns(use_llm=False, output=None, json=False)) == 0
    assert "分拣结果" in capsys.readouterr().out
    assert fc._cmd_triage(fb, _ns(use_llm=True, output=None, json=True)) == 0
    assert '"kept"' in capsys.readouterr().out
    out_json = tmp_path / "triage.json"
    assert fc._cmd_triage(fb, _ns(use_llm=False, output=str(out_json), json=True)) == 0
    assert "分拣结果已写入" in capsys.readouterr().out and out_json.read_text(encoding="utf-8").startswith("{")
    out_txt = tmp_path / "triage.txt"
    assert fc._cmd_triage(fb, _ns(use_llm=False, output=str(out_txt), json=False)) == 0
    assert "分拣结果" in out_txt.read_text(encoding="utf-8")

    assert fc._cmd_report(fb, _ns(format="markdown", output=None)) == 0
    assert "report:markdown" in capsys.readouterr().out
    report_path = tmp_path / "report.md"
    assert fc._cmd_report(fb, _ns(format="json", output=str(report_path))) == 0
    assert report_path.read_text(encoding="utf-8") == "report:json"


def test_feedback_cli_submit_and_attachment_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fb = _FakeFeedback(tmp_path)
    base = dict(
        type="bug",
        title="启动失败",
        description="点击图标没有任何窗口",
        no_logs=False,
        steps="1. 双击",
        expected="出现主窗口",
        actual="无反应",
        contact="QQ 123",
        json=False,
        attach=None,
    )
    assert fc._cmd_submit(fb, _ns(**base)) == 0
    payload = fb.submitted[-1]
    assert payload["include_logs"] is True and payload["contact"] == "QQ 123"
    assert "已提交反馈" in capsys.readouterr().out

    fb.submit_result = {"ticket": "", "status_label": "离线暂存", "queued": True}
    fb._raise_submit = True
    args = _ns(**{**base, "json": True})
    assert fc._cmd_submit(fb, args) == 1
    assert "bad payload" in capsys.readouterr().err
    fb._raise_submit = False
    assert fc._cmd_submit(fb, _ns(**{**base, "json": True})) == 0
    assert "queued" in capsys.readouterr().out
    assert fc._cmd_submit(fb, _ns(**{**base, "no_logs": True})) == 0
    assert fb.submitted[-1]["include_logs"] is False

    missing = tmp_path / "missing.log"
    assert fc._cmd_submit(fb, _ns(**{**base, "attach": [str(missing)]})) == 1
    assert "不存在" in capsys.readouterr().err

    monkeypatch.setitem(fc.LIMITS, "attachment_size_max", 4)
    big = tmp_path / "big.log"
    big.write_text("12345", encoding="utf-8")
    assert fc._cmd_submit(fb, _ns(**{**base, "attach": [str(big)]})) == 1
    assert "超过 10MB" in capsys.readouterr().err

    monkeypatch.setitem(fc.LIMITS, "attachment_size_max", 100)
    monkeypatch.setitem(fc.LIMITS, "attachments_max", 1)
    one = tmp_path / "one.txt"
    one.write_text("a", encoding="utf-8")
    two = tmp_path / "two.txt"
    two.write_text("b", encoding="utf-8")
    assert fc._cmd_submit(fb, _ns(**{**base, "attach": [str(one), str(two)]})) == 1
    assert "最多只能添加 1 个附件" in capsys.readouterr().err

    assert fc._cmd_submit(fb, _ns(**{**base, "attach": [str(one)]})) == 0
    attachment = fb.submitted[-1]["attachments"][0]
    assert attachment["name"] == "one.txt" and attachment["content_b64"] == "YQ=="
    capsys.readouterr()


def test_feedback_cli_config_llm_and_dispatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fb = _FakeFeedback(tmp_path)
    assert (
        fc._cmd_config(
            fb,
            _ns(
                test=True,
                json=True,
                backend=None,
                remote_url=None,
                supabase_url=None,
                supabase_anon_key=None,
                timeout=None,
                log_lines=None,
            ),
        )
        == 0
    )
    assert '"ok": true' in capsys.readouterr().out
    fb.health_ok = False
    args_test = _ns(
        test=True,
        json=False,
        backend=None,
        remote_url=None,
        supabase_url=None,
        supabase_anon_key=None,
        timeout=None,
        log_lines=None,
    )
    assert fc._cmd_config(fb, args_test) == 1
    assert "连接失败" in capsys.readouterr().out
    fb.health_ok = True
    assert fc._cmd_config(fb, args_test) == 0
    assert "连接成功" in capsys.readouterr().out

    patch_args = _ns(
        test=False,
        json=False,
        backend="remote",
        remote_url="https://feedback.example",
        supabase_url="https://demo.supabase.co",
        supabase_anon_key="public-anon-placeholder",
        timeout=12,
        log_lines=50,
    )
    assert fc._cmd_config(fb, patch_args) == 0
    assert fb.updated_config[-1]["timeout_seconds"] == 12
    out = capsys.readouterr().out
    assert "自建服务" in out and "https://feedback.example" in out
    assert (
        fc._cmd_config(
            fb,
            _ns(
                test=False,
                json=True,
                backend=None,
                remote_url=None,
                supabase_url=None,
                supabase_anon_key=None,
                timeout=None,
                log_lines=None,
            ),
        )
        == 0
    )
    assert '"backend"' in capsys.readouterr().out

    llm_args = _ns(
        base_url="http://127.0.0.1:8000/v1",
        model="local-model",
        api_key="placeholder-not-a-real-key",
        clear_key=False,
        enable=True,
        disable=False,
        json=False,
    )
    assert fc._cmd_llm(fb, llm_args) == 0
    assert "分拣模型：启用" in capsys.readouterr().out
    capsys.readouterr()
    assert (
        fc._cmd_llm(
            fb, _ns(base_url=None, model=None, api_key=None, clear_key=True, enable=False, disable=True, json=True)
        )
        == 0
    )
    assert '"enabled"' in capsys.readouterr().out
    assert (
        fc._cmd_llm(
            fb, _ns(base_url=None, model=None, api_key=None, clear_key=False, enable=False, disable=False, json=False)
        )
        == 0
    )
    capsys.readouterr()

    monkeypatch.setattr(fc, "_resolve_service", lambda data_dir: SimpleNamespace(feedback=fb))
    assert (
        fc.cmd_feedback(_ns(feedback_command="list", data_dir=None, status=None, query=None, limit=5, json=True)) == 0
    )
    capsys.readouterr()
    with pytest.raises(FeedbackError, match="未知的反馈子命令"):
        fc.cmd_feedback(_ns(feedback_command="does-not-exist", data_dir=None))


def test_feedback_cli_serve_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fb = _FakeFeedback(tmp_path)
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.endswith("feedback.server"):
            raise ImportError("server unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert fc._cmd_serve(fb, _ns(host="127.0.0.1", port=8790, db=None)) == 1
    assert "尚未落地" in capsys.readouterr().err

    monkeypatch.setattr(builtins, "__import__", real_import)
    calls: list[tuple[str, int]] = []
    fake_uvicorn = SimpleNamespace(run=lambda app, host, port: calls.append((host, port)))
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.delenv("LAH_FEEDBACK_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("LAH_FEEDBACK_STATE_SECRET", raising=False)
    assert fc._cmd_serve(fb, _ns(host="127.0.0.1", port=8790, db=str(tmp_path / "fb1.db"))) == 0
    out = capsys.readouterr().out
    assert "反馈服务启动" in out
    monkeypatch.setenv("LAH_FEEDBACK_ADMIN_TOKEN", "placeholder-admin-token")
    assert fc._cmd_serve(fb, _ns(host="0.0.0.0", port=9000, db=str(tmp_path / "fb2.db"))) == 0
    assert calls == [("127.0.0.1", 8790), ("0.0.0.0", 9000)]


def test_instance_and_fsutil_and_antidebug_helpers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lock = instance.SingleInstanceLock(tmp_path)
    assert lock.is_locked_by_other() is False
    lock.held = True
    assert lock.is_locked_by_other() is False
    lock.held = False
    lock.meta_file.write_text('{"pid": 999999}', encoding="utf-8")
    assert lock.is_locked_by_other() is True
    assert instance._process_image_basename(0) == ""
    monkeypatch.setattr(instance.sys, "platform", "linux")
    monkeypatch.setattr(instance, "send_show_command", lambda *_a, **_k: False)
    assert instance._process_image_basename(123) == ""
    assert instance.wake_existing_instance(tmp_path) is False

    called: dict[str, Any] = {}

    def fake_win_dll(name: str, **_kwargs: Any) -> Any:
        called["dll"] = name
        if name == "kernel32":

            def _open_process(*_args: Any) -> int:
                return 7

            def _query_image(_handle: int, _flags: int, buf: Any, _size: Any) -> int:
                buf.value = r"C:\Apps\LocalAIHub.exe"
                return 1

            def _close_handle(handle: int) -> None:
                called["closed"] = handle

            return SimpleNamespace(
                OpenProcess=_open_process, QueryFullProcessImageNameW=_query_image, CloseHandle=_close_handle
            )

        return SimpleNamespace(
            IsIconic=lambda *_a: 0,
            IsWindowVisible=lambda *_a: 1,
            ShowWindowAsync=lambda *_a: 1,
            BringWindowToTop=lambda *_a: 1,
            SetForegroundWindow=lambda *_a: 1,
        )

    monkeypatch.setattr(instance.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", fake_win_dll)
    assert instance._process_image_basename(321) == "LocalAIHub.exe"

    monkeypatch.setattr(instance, "_list_titled_windows", lambda prefix: [])
    assert instance.wake_existing_instance(tmp_path) is False
    monkeypatch.setattr(instance, "_list_titled_windows", lambda prefix: [(1, 10, "Local AI Hub")])
    monkeypatch.setattr(instance, "_select_instance_windows", lambda *a, **k: ([], [(1, 10, "Other")]))
    assert instance.wake_existing_instance(tmp_path) is False
    monkeypatch.setattr(instance, "_select_instance_windows", lambda *a, **k: ([(1, 10, "Local AI Hub")], []))
    monkeypatch.setattr(instance, "_restore_window_handles", lambda user32, selected: 0)
    assert instance.wake_existing_instance(tmp_path) is False
    monkeypatch.setattr(instance, "_restore_window_handles", lambda user32, selected: 1)
    assert instance.wake_existing_instance(tmp_path) is True

    closed: list[int] = []
    monkeypatch.setattr(fsutil.os, "name", "posix")
    monkeypatch.setattr(fsutil.os, "open", lambda path, flags: 55)
    monkeypatch.setattr(fsutil.os, "fsync", lambda fd: None)
    monkeypatch.setattr(fsutil.os, "close", lambda fd: closed.append(fd))
    fsutil._fsync_dir(tmp_path)
    assert closed == [55]
    monkeypatch.setattr(fsutil.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("fsync")))
    fsutil._fsync_dir(tmp_path)
    assert closed == [55, 55]
    monkeypatch.setattr(fsutil.os, "open", lambda path, flags: (_ for _ in ()).throw(OSError("open")))
    fsutil._fsync_dir(tmp_path)
    monkeypatch.setattr(fsutil, "_replace_with_retry", lambda tmp, target: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        fsutil.atomic_write_text(tmp_path / "a.txt", "hello")
    assert not list(tmp_path.glob(".a.txt.*"))

    monkeypatch.setattr(antidebug.sys, "platform", "linux")
    assert antidebug._probe_is_debugger_present() is False
    assert antidebug._probe_remote_debugger_present() is False
    monkeypatch.setattr(antidebug.sys, "platform", "win32")

    class _FakeKernel:
        def IsDebuggerPresent(self) -> int:
            return 1

        def GetCurrentProcess(self) -> int:
            return 1

        def CheckRemoteDebuggerPresent(self, _handle: int, _present: Any) -> int:
            return 0

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=_FakeKernel()), raising=False)
    assert antidebug._probe_is_debugger_present() is True
    assert antidebug._probe_remote_debugger_present() is False
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace()), raising=False)
    assert antidebug._probe_is_debugger_present() is False
    assert antidebug._probe_remote_debugger_present() is False


def test_workflow_graph_ui_normalization_and_validation_branches(tmp_path: Path) -> None:
    from local_ai_hub.drama import workflow_graph as wg

    links = wg._normalize_ui_links(
        [
            [1, 10, 0, 20, 0, "IMAGE"],
            ["bad", 10, 0, 20, 0],
            {"id": 2, "origin_id": 10, "origin_slot": 0, "target_id": 20, "target_slot": 1},
            {"id": "bad"},
        ]
    )
    assert set(links) == {1, 2}
    links_dict = wg._normalize_ui_links(
        {"a": {"id": 3, "origin_id": 1, "origin_slot": 0, "target_id": 2, "target_slot": 0}, "b": {"id": "x"}}
    )
    assert 3 in links_dict

    assert wg._expand_single_subgraph_blueprint({}) is None
    assert wg._expand_single_subgraph_blueprint({"nodes": [{"id": 1}], "links": [1]}) is None
    assert wg._expand_single_subgraph_blueprint({"nodes": ["bad"]}) is None
    assert wg._expand_single_subgraph_blueprint({"nodes": [{"id": 1, "type": "x"}]}) is None
    assert (
        wg._expand_single_subgraph_blueprint({"nodes": [{"id": 1, "type": "x"}], "definitions": {"subgraphs": []}})
        is None
    )

    blueprint = {
        "nodes": [
            {
                "id": 10,
                "type": "sg-1",
                "widgets_values": ["outer", "second-outer"],
                "widgets_values_named": {"text": "named-override"},
            }
        ],
        "definitions": {
            "subgraphs": [
                {
                    "id": "sg-1",
                    "inputs": [{"name": "text"}, {"name": "negative"}],
                    "nodes": [
                        {
                            "id": 1,
                            "type": "CLIPTextEncode",
                            "inputs": [{"name": "text", "widget": {"name": "text"}, "link": 100}],
                            "widgets_values": ["old"],
                        },
                        {
                            "id": 2,
                            "type": "CLIPTextEncode",
                            "inputs": [{"name": "text", "link": 101}],
                            "widgets_values": ["old2"],
                        },
                    ],
                    "links": [
                        [100, -10, 0, 1, 0, "STRING"],
                        [101, -10, 1, 2, 0, "STRING"],
                        [102, 1, 0, 2, 0, "STRING"],
                        [103, -10, 0, 999, 0, "STRING"],
                    ],
                }
            ]
        },
    }
    expanded = wg._expand_single_subgraph_blueprint(blueprint)
    assert expanded is not None
    by_id = {node["id"]: node for node in expanded["nodes"]}
    assert by_id[1]["widgets_values_named"]["text"] == "named-override"
    assert by_id[1]["widgets_values"] == ["named-override"]
    assert by_id[2]["widgets_values_named"]["text"] == "second-outer"
    assert len(expanded["links"]) == 1 and expanded["links"][0][0] == 102

    assert wg.validate_api_graph(None)["valid"] is False
    missing_type = wg.validate_api_graph({"1": {}})
    assert any("缺少 class_type" in err for err in missing_type["errors"])
    template = wg.validate_api_graph(
        {"1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "{{model}}"}}},
        models_dir=tmp_path,
    )
    assert "1.ckpt_name={{model}}" in template["template_tokens"]
    placeholder = wg.validate_api_graph(
        {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "__MISSING__"}},
            "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "hello"}},
        }
    )
    assert "1.ckpt_name=__MISSING__" in placeholder["placeholders"]
