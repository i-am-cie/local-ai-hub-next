"""AI 3D 建模：真实后端链路（专业模式）。

本服务把用户需求交给一个真实可用的对话模型，生成一段受静态安全校验的
Blender ``bpy`` Python 建模脚本；脚本经用户审批后，再由一个**独立的、受信任
的 headless Blender 进程**在隔离项目目录内执行，输出 ``model.blend`` /
``model.glb`` / ``model.obj`` / ``preview.png``。

安全要点（不能只靠提示词）：

- 生成脚本在 AST 层做白名单/黑名单静态校验：仅允许 ``bpy`` / ``mathutils`` /
  ``math`` 导入；禁止文件、网络、子进程、删除、外部资产、动态执行与反射。
- 执行必须显式 ``approved=True`` 且匹配最新待审批计划；项目目录严格落在
  ``outputs_dir/ai_3d/<safe_id>/`` 之下，ID 正则校验防路径越权。
- 执行前备份现有产物；失败 / 取消 / 超时自动恢复备份并保留报错日志。
- 端点 API Key 仅在内部调用时读取，status / 日志 / 报错中一律不出现。

本模块不修改任何共享文件；由主智能体在容器中以 ``Ai3dService(container)``
装配。
"""

from __future__ import annotations

import ast
import contextlib
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from local_ai_hub.fsutil import atomic_write_json
from local_ai_hub.lifecycle.services.endpoints import EndpointService
from local_ai_hub.lifecycle.services.workbench import OPENAI_COMPATIBLE_RUNTIMES, openai_chat
from local_ai_hub.winproc import hidden_subprocess_kwargs

# --------------------------------------------------------------------------- limits
MAX_PROMPT_LEN = 4000
MAX_SCRIPT_LEN = 20000
MAX_SCRIPT_TOKENS = 4096
DEFAULT_TIMEOUT = 120
MIN_TIMEOUT = 10
MAX_TIMEOUT = 600
MAX_BACKUPS = 5
MAX_HISTORY = 20

#: 项目 ID：字母数字开头，允许 - _ 与字母数字，防止 ``..`` / 绝对路径 / 盘符越权。
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_BAD_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")

#: 受信任白名单导入的模块根。
_ALLOWED_IMPORT_ROOTS = {"bpy", "mathutils", "math"}
#: 明确禁止导入的模块（子模块也一并拒绝）。
_FORBIDDEN_IMPORTS = {
    "os", "sys", "subprocess", "socket", "requests", "urllib", "http", "http.client",
    "shutil", "pathlib", "ctypes", "importlib", "platform", "inspect", "pickle",
    "json", "sqlite3", "multiprocessing", "threading", "asyncio",
}
#: 禁止的内建函数 / 反射与动态执行入口。
_FORBIDDEN_NAMES = {
    "__import__", "eval", "exec", "compile", "open", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "input", "breakpoint", "help",
    "reload", "__build_class__", "memoryview", "license", "copyright",
}
#: 禁止的对象属性（删除 / 卸载 / 外部资产 / 文件读写 / 算子名片段）。
_FORBIDDEN_ATTRS = {
    "remove", "unlink", "delete", "select_delete", "clear", "load", "reload", "save",
    "save_as_mainfile", "open_mainfile", "open", "read", "write", "export",
    "import", "copy", "copy_previous", "libraries", "filepath", "filepath_raw",
    "exec", "eval", "system", "popen", "spawn", "run", "call",
}
#: 允许的 ``bpy.ops.<category>.<op>`` 算子白名单。
_ALLOWED_OPS: dict[str, set[str]] = {
    "mesh": {
        "primitive_cube_add", "primitive_cylinder_add", "primitive_sphere_add",
        "primitive_uv_sphere_add", "primitive_torus_add", "primitive_plane_add",
        "primitive_cone_add", "primitive_monkey_add", "primitive_circle_add",
        "primitive_grid_add",
    },
    "object": {
        "modifier_add", "shade_smooth", "shade_flat", "shade_auto_smooth",
        "transform_apply", "origin_set", "join", "convert", "mode_set",
        "select_all", "location_clear", "scale_clear", "rotation_clear",
    },
    "transform": {"translate", "rotate", "resize"},
    "material": {"new", "slot_assign"},
}
#: 解释器允许的安全内建（不暴露真实 builtins）。
_SAFE_BUILTIN_CALLS = {
    "range", "len", "int", "float", "abs", "min", "max", "round", "sum",
    "enumerate", "list", "tuple", "dict", "str", "bool",
}
#: 允许的 math.* 函数与 mathutils 构造器。
_SAFE_MATH_CALLS = {
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "radians",
    "degrees", "floor", "ceil", "fabs", "pow", "exp", "log",
}
_SAFE_MATHUTILS_CALLS = {"Vector", "Euler", "Matrix", "Color", "Quaternion"}
#: 受限 AST 解释器允许的节点类型（不允许函数/类/异常/上下文管理器等）。
_ALLOWED_AST_NODES = (
    ast.Module, ast.Import, ast.ImportFrom, ast.ImportAlias if hasattr(ast, "ImportAlias") else ast.alias,
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.For, ast.If, ast.Pass,
    ast.Tuple, ast.List, ast.Dict, ast.Set, ast.Constant, ast.Name, ast.Load, ast.Store,
    ast.Attribute, ast.Subscript, ast.Slice, ast.Starred, ast.keyword,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Call, ast.arguments, ast.arg,
)
_FORBIDDEN_REFLECTION_ATTRS = {
    "__class__", "__bases__", "__base__", "__subclasses__", "__globals__",
    "__builtins__", "__getattribute__", "__dict__", "__init__", "__mro__",
    "__code__", "__closure__", "__reduce__", "__module__", "__loader__",
}
#: 字符串字面量中禁止出现的危险模式。
_FORBIDDEN_STRING_PATTERNS = [
    re.compile(r"https?://", re.I),
    re.compile(r"file://", re.I),
    re.compile(r"\.\."),
    re.compile(r"^[A-Za-z]:[\\/]"),
    re.compile(r"/home/|/Users/|/root/|/tmp/"),
]

#: 受信任 runner 内嵌的受限 AST 解释器：不调用 exec/eval，不暴露 builtins。
_SAFE_INTERPRETER_SOURCE = r"""
import ast as _ast

class _SafeScriptError(Exception):
    pass

_ALLOWED_OPS = {
    "mesh": {
        "primitive_cube_add", "primitive_cylinder_add", "primitive_sphere_add",
        "primitive_uv_sphere_add", "primitive_torus_add", "primitive_plane_add",
        "primitive_cone_add", "primitive_monkey_add", "primitive_circle_add",
        "primitive_grid_add",
    },
    "object": {
        "modifier_add", "shade_smooth", "shade_flat", "shade_auto_smooth",
        "transform_apply", "origin_set", "join", "convert", "mode_set",
        "select_all", "location_clear", "scale_clear", "rotation_clear",
    },
    "transform": {"translate", "rotate", "resize"},
    "material": {"new", "slot_assign"},
}
_DENY_ATTRS = {
    "remove", "unlink", "delete", "select_delete", "clear", "load", "reload", "save",
    "save_as_mainfile", "open_mainfile", "open", "read", "write", "export",
    "import", "copy", "copy_previous", "libraries", "filepath", "filepath_raw",
    "exec", "eval", "system", "popen", "spawn", "run", "call", "ops",
}
_SAFE_NAMES = {
    "range": range, "len": len, "int": int, "float": float, "abs": abs,
    "min": min, "max": max, "round": round, "sum": sum, "enumerate": enumerate,
    "list": list, "tuple": tuple, "dict": dict, "str": str, "bool": bool,
}
_MATH_CALLS = {
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "radians",
    "degrees", "floor", "ceil", "fabs", "pow", "exp", "log",
}
_MATHUTILS_CALLS = {"Vector", "Euler", "Matrix", "Color", "Quaternion"}
_IMPORT_ROOTS = {"bpy", "math", "mathutils"}

def _check_attr(name):
    if not isinstance(name, str) or not name or name.startswith("_") or name in _DENY_ATTRS:
        raise _SafeScriptError("forbidden attribute: " + str(name))
    return name

def _safe_getattr(obj, name):
    return getattr(obj, _check_attr(name))

def _is_ops_func(func):
    if not isinstance(func, _ast.Attribute):
        return False
    cat = func.value
    if not isinstance(cat, _ast.Attribute):
        return False
    ops = cat.value
    if not isinstance(ops, _ast.Attribute) or ops.attr != "ops":
        return False
    root = ops.value
    return isinstance(root, _ast.Name) and root.id == "bpy"

def _root_name(node):
    cur = node
    while isinstance(cur, _ast.Attribute):
        cur = cur.value
    return cur.id if isinstance(cur, _ast.Name) else ""

def _binop(op, left, right):
    t = type(op)
    if t is _ast.Add: return left + right
    if t is _ast.Sub: return left - right
    if t is _ast.Mult: return left * right
    if t is _ast.Div: return left / right
    if t is _ast.FloorDiv: return left // right
    if t is _ast.Mod: return left % right
    if t is _ast.Pow: return left ** right
    raise _SafeScriptError("forbidden operator")

def _compare(op, left, right):
    t = type(op)
    if t is _ast.Eq: return left == right
    if t is _ast.NotEq: return left != right
    if t is _ast.Lt: return left < right
    if t is _ast.LtE: return left <= right
    if t is _ast.Gt: return left > right
    if t is _ast.GtE: return left >= right
    if t is _ast.In: return left in right
    if t is _ast.NotIn: return left not in right
    raise _SafeScriptError("forbidden comparison")

def _eval(node, env, budget):
    budget[0] -= 1
    if budget[0] < 0:
        raise _SafeScriptError("script step budget exceeded")
    t = type(node)
    if t is _ast.Constant:
        return node.value
    if t is _ast.Name:
        if node.id.startswith("_"):
            raise _SafeScriptError("forbidden identifier: " + node.id)
        if node.id in env:
            return env[node.id]
        if node.id in _SAFE_NAMES:
            return _SAFE_NAMES[node.id]
        raise _SafeScriptError("unknown name: " + node.id)
    if t is _ast.Attribute:
        return _safe_getattr(_eval(node.value, env, budget), node.attr)
    if t is _ast.Tuple:
        return tuple(_eval(x, env, budget) for x in node.elts)
    if t is _ast.List:
        return [_eval(x, env, budget) for x in node.elts]
    if t is _ast.Set:
        return {_eval(x, env, budget) for x in node.elts}
    if t is _ast.Dict:
        return {(_eval(k, env, budget) if k is not None else None): _eval(v, env, budget)
                for k, v in zip(node.keys, node.values)}
    if t is _ast.BinOp:
        return _binop(node.op, _eval(node.left, env, budget), _eval(node.right, env, budget))
    if t is _ast.UnaryOp:
        val = _eval(node.operand, env, budget)
        if type(node.op) is _ast.USub: return -val
        if type(node.op) is _ast.UAdd: return +val
        if type(node.op) is _ast.Not: return not val
        raise _SafeScriptError("forbidden unary operator")
    if t is _ast.BoolOp:
        if type(node.op) is _ast.And:
            out = True
            for x in node.values:
                out = _eval(x, env, budget)
                if not out: return out
            return out
        if type(node.op) is _ast.Or:
            out = False
            for x in node.values:
                out = _eval(x, env, budget)
                if out: return out
            return out
    if t is _ast.Compare:
        left = _eval(node.left, env, budget)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, env, budget)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    if t is _ast.IfExp:
        return _eval(node.body, env, budget) if _eval(node.test, env, budget) else _eval(node.orelse, env, budget)
    if t is _ast.Subscript:
        obj = _eval(node.value, env, budget)
        idx = _eval(node.slice, env, budget) if not isinstance(node.slice, _ast.Slice) else slice(
            _eval(node.slice.lower, env, budget) if node.slice.lower else None,
            _eval(node.slice.upper, env, budget) if node.slice.upper else None,
            _eval(node.slice.step, env, budget) if node.slice.step else None,
        )
        return obj[idx]
    if t is _ast.Call:
        func = node.func
        args = []
        for a in node.args:
            if isinstance(a, _ast.Starred):
                args.extend(_eval(a.value, env, budget))
            else:
                args.append(_eval(a, env, budget))
        kwargs = {}
        for kw in node.keywords:
            if kw.arg is None:
                raise _SafeScriptError("forbidden **kwargs call")
            kwargs[kw.arg] = _eval(kw.value, env, budget)
        if isinstance(func, _ast.Name):
            if func.id in _SAFE_NAMES:
                return _SAFE_NAMES[func.id](*args, **kwargs)
            raise _SafeScriptError("forbidden call: " + func.id)
        if isinstance(func, _ast.Attribute):
            _check_attr(func.attr)
            if _is_ops_func(func):
                cat = func.value.attr
                op = func.attr
                if op not in _ALLOWED_OPS.get(cat, set()):
                    raise _SafeScriptError("forbidden operator: " + cat + "." + op)
                target = getattr(bpy.ops, cat)
                fn = getattr(target, op)
                return fn(*args, **kwargs)
            root = _root_name(func)
            if root == "math" and func.attr in _MATH_CALLS:
                return getattr(math, func.attr)(*args, **kwargs)
            if root == "mathutils" and func.attr in _MATHUTILS_CALLS:
                return getattr(mathutils, func.attr)(*args, **kwargs)
            raise _SafeScriptError("forbidden method call: " + func.attr)
        raise _SafeScriptError("forbidden dynamic call")
    raise _SafeScriptError("forbidden expression: " + type(node).__name__)

def _assign_target(target, value, env, budget):
    t = type(target)
    if t is _ast.Name:
        if target.id.startswith("_"):
            raise _SafeScriptError("forbidden identifier: " + target.id)
        env[target.id] = value
        return
    if t in (_ast.Tuple, _ast.List):
        values = list(value)
        if len(values) != len(target.elts):
            raise _SafeScriptError("unpack length mismatch")
        for elt, val in zip(target.elts, values):
            _assign_target(elt, val, env, budget)
        return
    if t is _ast.Attribute:
        obj = _eval(target.value, env, budget)
        setattr(obj, _check_attr(target.attr), value)
        return
    if t is _ast.Subscript:
        obj = _eval(target.value, env, budget)
        idx = _eval(target.slice, env, budget)
        obj[idx] = value
        return
    raise _SafeScriptError("forbidden assignment target")

def _exec_block(body, env, budget):
    for stmt in body:
        _exec_stmt(stmt, env, budget)

def _exec_stmt(stmt, env, budget):
    budget[0] -= 1
    if budget[0] < 0:
        raise _SafeScriptError("script step budget exceeded")
    t = type(stmt)
    if t is _ast.Import:
        for alias in stmt.names:
            root = alias.name.split(".")[0]
            if root not in _IMPORT_ROOTS or root not in globals() and root != "bpy":
                raise _SafeScriptError("forbidden import: " + alias.name)
            if root == "bpy":
                value = bpy
            elif root == "math":
                value = math
            else:
                value = mathutils
            name = alias.asname or root
            if name.startswith("_"):
                raise _SafeScriptError("forbidden alias: " + name)
            env[name] = value
        return
    if t is _ast.ImportFrom:
        root = (stmt.module or "").split(".")[0]
        if root not in _IMPORT_ROOTS:
            raise _SafeScriptError("forbidden import: " + str(stmt.module))
        base = bpy if root == "bpy" else (math if root == "math" else mathutils)
        for alias in stmt.names:
            if alias.name == "*" or alias.name.startswith("_"):
                raise _SafeScriptError("forbidden import symbol: " + alias.name)
            env[alias.asname or alias.name] = _safe_getattr(base, alias.name)
        return
    if t is _ast.Assign:
        value = _eval(stmt.value, env, budget)
        for target in stmt.targets:
            _assign_target(target, value, env, budget)
        return
    if t is _ast.AnnAssign:
        if stmt.value is not None:
            _assign_target(stmt.target, _eval(stmt.value, env, budget), env, budget)
        return
    if t is _ast.AugAssign:
        cur = _eval(stmt.target, env, budget)
        value = _binop(stmt.op, cur, _eval(stmt.value, env, budget))
        _assign_target(stmt.target, value, env, budget)
        return
    if t is _ast.Expr:
        _eval(stmt.value, env, budget)
        return
    if t is _ast.Pass:
        return
    if t is _ast.For:
        count = 0
        for item in _eval(stmt.iter, env, budget):
            count += 1
            if count > 1000:
                raise _SafeScriptError("loop limit exceeded")
            _assign_target(stmt.target, item, env, budget)
            _exec_block(stmt.body, env, budget)
        return
    if t is _ast.If:
        if _eval(stmt.test, env, budget):
            _exec_block(stmt.body, env, budget)
        else:
            _exec_block(stmt.orelse, env, budget)
        return
    raise _SafeScriptError("forbidden statement: " + type(stmt).__name__)

def _run_safe_script(code):
    tree = _ast.parse(code)
    env = {"bpy": bpy, "math": math, "mathutils": mathutils, "__builtins__": {}}
    budget = [200000]
    _exec_block(tree.body, env, budget)
"""

#: 纳入备份 / 恢复的产物文件。
_ARTIFACTS = ("generated_script.py", "model.blend", "model.glb", "model.obj", "preview.png")


class Ai3dError(Exception):
    """AI 3D 建模链路中的用户可读错误。"""


class Ai3dCancelled(Ai3dError):
    """执行被用户取消（或超时中断）。"""


def _now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def _parse_version(text: str) -> str | None:
    match = re.search(r"Blender\s+([0-9][0-9A-Za-z.\-_]*)", text or "")
    return match.group(1) if match else None


class Ai3dService:
    """专业模式「AI 3D 建模」服务。"""

    def __init__(self, container: Any) -> None:
        self.c = container
        self.paths = container.paths
        self.outputs_dir = getattr(self.paths, "outputs_dir", Path(self.paths.data_dir) / "outputs")
        self._endpoints = EndpointService(self.paths)
        self._lock = threading.RLock()
        #: project_id -> {"event": Event, "proc": Popen | None}
        self._active: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ config
    def _config_file(self) -> Path:
        return Path(self.paths.data_dir) / "ai_3d_config.json"

    def _load_config(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._config_file().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        return {
            "blender_path": str(raw.get("blender_path") or ""),
            "model_ref": str(raw.get("model_ref") or ""),
            "timeout": int(raw.get("timeout") or DEFAULT_TIMEOUT),
        }

    def _save_config(self, config: dict[str, Any]) -> dict[str, Any]:
        atomic_write_json(self._config_file(), config)
        return config

    # ------------------------------------------------------------- blender
    def _blender_candidates(self) -> list[tuple[str, str]]:
        """Return ``(source, path)`` 候选列表，按优先级排序。"""

        candidates: list[tuple[str, str]] = []

        def _add(source: str, raw: str) -> None:
            if raw and raw not in (p for _, p in candidates):
                candidates.append((source, raw))

        env_path = os.environ.get("LAH_BLENDER_PATH") or os.environ.get("BLENDER_PATH")
        if env_path:
            _add("env", env_path)

        saved = self._load_config().get("blender_path")
        if saved:
            _add("config", saved)

        which_path = shutil.which("blender") or shutil.which("blender.exe")
        if which_path:
            _add("path", which_path)

        # Windows 常见安装目录：Program Files\Blender Foundation\**\blender.exe
        program_roots = [
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMW6432"),
            os.environ.get("PROGRAMFILES(X86)"),
        ]
        for root in program_roots:
            if root:
                pattern = os.path.join(root, "Blender Foundation", "**", "blender.exe")
                for hit in sorted(glob.glob(pattern, recursive=True)):
                    _add("program_files", hit)

        # 固定盘符下的 AItools 目录（本机 D:\AItools\Blender\blender.exe）。
        if os.name == "nt":
            for drive in "CDEFGH":
                for rel in ("AItools\\Blender\\blender.exe", "AItools\\blender\\blender.exe"):
                    _add("fixed_drive", f"{drive}:\\{rel}")

        tools_root = os.environ.get("LAH_TOOLS_ROOT")
        if tools_root:
            _add("tools_root", os.path.join(tools_root, "Blender", "blender.exe"))

        return candidates

    @staticmethod
    def _valid_blender_executable(path: str) -> bool:
        if not path:
            return False
        p = Path(path)
        if p.name.lower() not in {"blender.exe", "blender"}:
            return False
        try:
            return p.is_file()
        except OSError:
            return False

    def _probe_blender_version(self, path: str) -> tuple[str | None, str | None]:
        """Run ``blender --version``; return ``(version, error)``."""

        try:
            proc = subprocess.run(
                [path, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                **hidden_subprocess_kwargs(),
            )
        except FileNotFoundError:
            return None, "可执行文件不存在"
        except subprocess.TimeoutExpired:
            return None, "版本探测超时"
        except OSError as exc:
            return None, f"无法启动：{exc.__class__.__name__}"
        text = (proc.stdout or "") + (proc.stderr or "")
        version = _parse_version(text)
        if proc.returncode != 0 and not version:
            return None, f"Blender 退出码 {proc.returncode}"
        return version, None

    def detect_blender(self) -> dict[str, Any]:
        """探测本机 Blender 安装结果（不读取 / 干扰运行中的 GUI 或 MCP）。"""

        for source, raw in self._blender_candidates():
            if not self._valid_blender_executable(raw):
                continue
            version, error = self._probe_blender_version(raw)
            if version:
                return {
                    "available": True,
                    "path": raw,
                    "version": version,
                    "source": source,
                    "error": None,
                }
        return {
            "available": False,
            "path": None,
            "version": None,
            "source": None,
            "error": "未检测到 Blender；可在配置中手动指定 blender.exe 路径。",
        }

    # --------------------------------------------------------------- models
    def _available_models(self) -> list[dict[str, Any]]:
        models: list[dict[str, Any]] = []
        seen: set[str] = set()

        workbench = getattr(self.c, "workbench", None)
        if workbench is not None:
            try:
                local_items = list(workbench.list_models())
            except Exception:  # noqa: BLE001 - 工作台异常不应阻断 3D 服务
                local_items = []
            for item in local_items:
                if item.get("workbench_type") != "chat" or not item.get("supported"):
                    continue
                uid = str(item.get("uid") or "")
                if not uid:
                    continue
                ref = f"local:{uid}"
                if ref in seen:
                    continue
                seen.add(ref)
                models.append({
                    "ref": ref,
                    "kind": "local",
                    "name": str(item.get("name") or item.get("model_id") or uid),
                    "runtime": str(item.get("runtime") or ""),
                    "endpoint": str(item.get("endpoint") or ""),
                    "runtime_model": str(item.get("runtime_model") or item.get("model_id") or ""),
                })

        try:
            endpoints = self._endpoints.list_endpoints()
        except Exception:  # noqa: BLE001
            endpoints = []
        for record in endpoints:
            if not record.get("enabled", True):
                continue
            protocol = str(record.get("protocol") or "")
            if protocol not in {"openai", "ollama"}:
                continue
            model_name = str(record.get("model") or "").strip()
            if not model_name:
                continue
            eid = str(record.get("id") or "")
            ref = f"endpoint:{eid}"
            if ref in seen:
                continue
            seen.add(ref)
            models.append({
                "ref": ref,
                "kind": "endpoint",
                "endpoint_id": eid,
                "name": str(record.get("name") or model_name),
                "protocol": protocol,
                "model": model_name,
                "endpoint": str(record.get("base_url") or ""),
            })
        return models

    def _resolve_model(self, ref: str | None) -> dict[str, Any] | None:
        if not ref:
            return None
        for model in self._available_models():
            if model["ref"] == ref:
                return model
        return None

    # ------------------------------------------------------------ LLM call
    def _invoke_local(self, model: dict[str, Any], messages: list[dict[str, str]], timeout: float) -> str:
        endpoint = model.get("endpoint") or "http://127.0.0.1:11434"
        runtime_model = model.get("runtime_model") or model.get("name") or ""
        if model.get("runtime") in OPENAI_COMPATIBLE_RUNTIMES:
            reply = openai_chat(
                endpoint,
                runtime_model,
                messages,  # type: ignore[arg-type]
                temperature=0.2,
                max_tokens=MAX_SCRIPT_TOKENS,
                timeout=timeout,
            )
            return str(reply.get("content") or "").strip()
        # Ollama 原生 /api/chat
        body = {"model": runtime_model, "messages": messages, "stream": False}
        from local_ai_hub.lifecycle.deploy.runner import http_json

        response = http_json(endpoint + "/api/chat", method="POST", json_body=body, timeout=timeout)
        message = response.get("message") or {}
        return str(message.get("content") or response.get("response") or "").strip()

    def _invoke_endpoint(self, model: dict[str, Any], messages: list[dict[str, str]], timeout: float) -> str:
        raw = self._endpoints.get_endpoint(model["endpoint_id"], reveal_secret=True)
        headers: dict[str, str] = dict(raw.get("headers") or {})
        api_key = str(raw.get("api_key") or "")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.setdefault("Accept", "application/json")
        base = str(raw.get("base_url") or "").rstrip("/")
        model_name = str(raw.get("model") or model["model"])

        if raw.get("protocol") == "ollama":
            body = {"model": model_name, "messages": messages, "stream": False}
            resp = httpx.post(base + "/api/chat", headers=headers, json=body, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            message = data.get("message") or {}
            return str(message.get("content") or data.get("response") or "").strip()

        if not base.endswith("/v1"):
            base = base + "/v1"
        body = {"model": model_name, "messages": messages, "temperature": 0.2,
                "max_tokens": MAX_SCRIPT_TOKENS, "stream": False}
        resp = httpx.post(base + "/chat/completions", headers=headers, json=body, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        message = (choices[0].get("message") if choices and isinstance(choices[0], dict) else None) or {}
        content = message.get("content") or message.get("reasoning_content") or ""
        if isinstance(content, list):
            content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
        return str(content or "").strip()

    def _invoke_llm(self, model_ref: str, messages: list[dict[str, str]], timeout: float) -> str:
        """内部 LLM 调用入口（测试可 monkeypatch 此方法注入 fake LLM）。"""

        model = self._resolve_model(model_ref)
        if model is None:
            raise Ai3dError("所选对话模型不可用，请重新选择。")
        try:
            if model["kind"] == "local":
                return self._invoke_local(model, messages, timeout)
            return self._invoke_endpoint(model, messages, timeout)
        except Ai3dError:
            raise
        except httpx.HTTPError as exc:
            raise Ai3dError(f"对话模型网络错误：{exc.__class__.__name__}") from exc
        except Exception as exc:  # noqa: BLE001
            raise Ai3dError(f"对话模型调用失败：{exc.__class__.__name__}") from exc

    # ------------------------------------------------------------ planning
    @staticmethod
    def _extract_code(text: str) -> str:
        raw = (text or "").strip()
        if not raw:
            return ""
        fence = re.search(r"```(?:python|py|bpy)?\s*\n(.*?)```", raw, re.S | re.I)
        if fence:
            return fence.group(1).strip("\n")
        return raw

    def _validate_script(self, code: str) -> tuple[bool, str | None]:
        """受限 AST 静态校验；与 runner 内的 AST 解释器使用同一白名单。"""

        if not code.strip():
            return False, "脚本为空"
        if len(code) > MAX_SCRIPT_LEN:
            return False, f"脚本过长（上限 {MAX_SCRIPT_LEN} 字符）"
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return False, f"语法错误：{exc.msg}"

        def _module_root(module: str) -> str:
            return (module or "").split(".")[0]

        # 预先收集合法 bpy.ops.<cat>.<op> 调用中的 `.ops` 属性节点 id，
        # 任何其他形式的 bpy.ops 引用（别名 / 反射 / 传参）都拒绝。
        allowed_ops_nodes: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and self._ops_call_parts(node.func) is not None:
                func = node.func
                assert isinstance(func, ast.Attribute)
                ops_attr = func.value.value  # type: ignore[attr-defined]
                allowed_ops_nodes.add(id(ops_attr))

        for node in ast.walk(tree):
            if not isinstance(node, _ALLOWED_AST_NODES):
                return False, f"不允许的语法结构：{node.__class__.__name__}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = _module_root(alias.name)
                    if root in _FORBIDDEN_IMPORTS or root not in _ALLOWED_IMPORT_ROOTS:
                        return False, f"禁止导入模块：{alias.name}"
                    if alias.asname and alias.asname.startswith("_"):
                        return False, f"禁止的别名：{alias.asname}"
            elif isinstance(node, ast.ImportFrom):
                root = _module_root(node.module or "")
                if node.level or root in _FORBIDDEN_IMPORTS or root not in _ALLOWED_IMPORT_ROOTS:
                    return False, f"禁止导入模块：{node.module or ''}"
                for alias in node.names:
                    if alias.name == "*" or alias.name.startswith("_") or (alias.asname or "").startswith("_"):
                        return False, f"禁止导入符号：{alias.name}"
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name):
                    if func.id in _FORBIDDEN_NAMES:
                        return False, f"禁止调用：{func.id}"
                    if func.id not in _SAFE_BUILTIN_CALLS:
                        return False, f"解释器禁止调用：{func.id}"
                elif isinstance(func, ast.Attribute):
                    if func.attr in _FORBIDDEN_ATTRS:
                        return False, f"禁止调用属性：.{func.attr}"
                    if func.attr.startswith("_"):
                        return False, f"禁止反射属性：.{func.attr}"
                    parts = self._ops_call_parts(func)
                    if parts is not None:
                        category_name, op_name = parts[2], parts[3]
                        allowed = _ALLOWED_OPS.get(category_name)
                        if allowed is None or op_name not in allowed:
                            return False, f"禁止的 bpy.ops 算子：{category_name}.{op_name}"
                        continue
                    root = self._attr_root_name(func)
                    if root == "math" and func.attr in _SAFE_MATH_CALLS:
                        continue
                    if root == "mathutils" and func.attr in _SAFE_MATHUTILS_CALLS:
                        continue
                    return False, f"解释器禁止调用：.{func.attr}"
                else:
                    return False, "解释器禁止动态调用"
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("_") or node.attr in _FORBIDDEN_REFLECTION_ATTRS:
                    return False, f"禁止反射属性：.{node.attr}"
                if node.attr in _FORBIDDEN_ATTRS:
                    return False, f"禁止访问属性：.{node.attr}"
                if node.attr == "ops" and id(node) not in allowed_ops_nodes:
                    return False, "禁止引用 bpy.ops（只能直接调用白名单算子）"
            elif isinstance(node, ast.Name):
                if node.id.startswith("_"):
                    return False, f"禁止下划线标识符：{node.id}"
                if node.id in _FORBIDDEN_NAMES:
                    return False, f"禁止标识符：{node.id}"
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and (
                        target.attr.startswith("_") or target.attr in _FORBIDDEN_ATTRS
                    ):
                        return False, f"禁止写入属性：.{target.attr}"
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for pattern in _FORBIDDEN_STRING_PATTERNS:
                    if pattern.search(node.value):
                        return False, f"脚本包含危险路径 / 链接片段：{pattern.pattern}"
        return True, None

    @staticmethod
    def _ops_call_parts(func: ast.expr) -> tuple[str, str, str, str] | None:
        """Return ``(root, 'ops', category, op)`` only for literal bpy.ops.<cat>.<op>."""

        if not isinstance(func, ast.Attribute):
            return None
        cat_node = func.value
        if not isinstance(cat_node, ast.Attribute):
            return None
        ops_node = cat_node.value
        if not isinstance(ops_node, ast.Attribute) or ops_node.attr != "ops":
            return None
        root_node = ops_node.value
        if not isinstance(root_node, ast.Name) or root_node.id != "bpy":
            return None
        return (root_node.id, "ops", cat_node.attr, func.attr)

    @staticmethod
    def _attr_root_name(node: ast.expr) -> str | None:
        cur: ast.expr = node
        while isinstance(cur, ast.Attribute):
            cur = cur.value
        return cur.id if isinstance(cur, ast.Name) else None

    def _system_prompt(self) -> str:
        return (
            "你是 Blender 建模脚本生成器。只输出一段合法的 Blender Python（bpy）脚本，"
            "使用 bpy、mathutils、math 构建网格、材质、灯光与相机；不要输出解释、不要 Markdown 段落，"
            "可以用 ```python 代码围栏包裹。执行时脚本从空白场景开始，不要清空或删除对象。"
            "脚本不得读写文件、不得联网、不得调用外部程序、不得加载外部资产。"
            "建模对象放在场景原点附近，便于自动预览；如需相机与灯光也可以自行设置。"
        )

    def plan(self, prompt: str, project_id: str | None = None, model_ref: str | None = None) -> dict[str, Any]:
        prompt = str(prompt or "").strip()
        if not prompt:
            raise Ai3dError("建模需求不能为空")
        if len(prompt) > MAX_PROMPT_LEN:
            raise Ai3dError(f"需求描述过长（上限 {MAX_PROMPT_LEN} 字符）")

        blender = self.detect_blender()
        if not blender["available"]:
            raise Ai3dError("未检测到可用的 Blender，无法生成建模脚本。请先在配置中指定 Blender 路径。")

        available = self._available_models()
        if not available:
            raise Ai3dError("未找到可用的对话模型（本地聊天模型或已启用的兼容端点），无法规划建模脚本。")

        config = self._load_config()
        resolved_ref = model_ref or config.get("model_ref") or available[0]["ref"]
        if self._resolve_model(resolved_ref) is None:
            raise Ai3dError("所选对话模型不可用，请重新选择。")

        project = self._load_project(project_id) if project_id else self._create_project(prompt)
        if project is None:
            raise Ai3dError("项目不存在或已损坏。")

        messages: list[dict[str, str]] = [{"role": "system", "content": self._system_prompt()}]
        context_lines: list[str] = []
        previous = project.get("pending_plan") or {}
        previous_script = str(previous.get("script") or "")
        if not previous_script:
            script_file = self._project_dir(project["project_id"]) / "generated_script.py"
            if script_file.is_file():
                with contextlib.suppress(OSError):
                    previous_script = script_file.read_text(encoding="utf-8").strip()
        if previous_script:
            context_lines.append("已有脚本（请在其基础上迭代，保持场景结构）：\n" + previous_script)
        if context_lines:
            messages.append({"role": "user", "content": "\n".join(context_lines)})
        messages.append({"role": "user", "content": f"建模需求：{prompt}"})

        timeout = int(config.get("timeout") or DEFAULT_TIMEOUT)
        raw = self._invoke_llm(resolved_ref, messages, float(timeout))
        script = self._extract_code(raw)
        ok, reason = self._validate_script(script)
        if not ok:
            raise Ai3dError(f"生成脚本未通过安全校验：{reason}")

        plan_id = uuid.uuid4().hex[:12]
        plan_record = {
            "plan_id": plan_id,
            "summary": prompt[:100],
            "script": script,
            "prompt": prompt,
            "model_ref": resolved_ref,
            "created_at": _now_iso(),
            "status": "pending",
            "approval": None,
        }
        project["pending_plan"] = plan_record
        project["prompt"] = prompt
        project["status"] = "pending"
        project["updated_at"] = _now_iso()
        self._write_project(project)
        # 审批前先把待执行脚本落到项目目录，便于查看与复核。
        (self._project_dir(project["project_id"]) / "generated_script.py").write_text(
            script, encoding="utf-8")

        return {
            "project_id": project["project_id"],
            "plan_id": plan_id,
            "summary": plan_record["summary"],
            "script": script,
            "model_ref": resolved_ref,
            "status": "pending",
        }

    # ----------------------------------------------------------- projects io
    def _base_dir(self) -> Path:
        return Path(self.outputs_dir) / "ai_3d"

    def _project_dir(self, project_id: str) -> Path:
        if not project_id or not PROJECT_ID_RE.match(project_id):
            raise Ai3dError("项目 ID 非法")
        base = self._base_dir().resolve()
        candidate = (base / project_id).resolve()
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise Ai3dError("项目路径越界，已拒绝") from exc
        return candidate

    @staticmethod
    def _slug_project_id(prompt: str) -> str:
        slug = _BAD_SLUG_RE.sub("-", prompt.strip().lower()).strip("-")[:24] or "model"
        return f"{slug}-{uuid.uuid4().hex[:6]}"

    def _create_project(self, prompt: str) -> dict[str, Any]:
        project_id = self._slug_project_id(prompt)
        project = {
            "project_id": project_id,
            "title": prompt[:60],
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "status": "pending",
            "prompt": prompt,
            "pending_plan": None,
            "history": [],
            "exports": {},
        }
        self._project_dir(project_id).mkdir(parents=True, exist_ok=True)
        self._write_project(project)
        return project

    def _write_project(self, project: dict[str, Any]) -> None:
        directory = self._project_dir(project["project_id"])
        directory.mkdir(parents=True, exist_ok=True)
        atomic_write_json(directory / "project.json", project)

    def _load_project(self, project_id: str) -> dict[str, Any] | None:
        directory = self._project_dir(project_id)
        meta = directory / "project.json"
        if not meta.is_file():
            return None
        try:
            raw = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            return None
        if not isinstance(raw, dict):
            return None
        raw.setdefault("project_id", project_id)
        return raw

    def get_project(self, project_id: str) -> dict[str, Any]:
        project = self._load_project(project_id)
        if project is None:
            raise Ai3dError("项目不存在")
        return self._project_view(project)

    def _project_view(self, project: dict[str, Any]) -> dict[str, Any]:
        directory = self._project_dir(project["project_id"])
        exports: dict[str, str] = {}
        for key, filename in (("blend", "model.blend"), ("glb", "model.glb"),
                              ("obj", "model.obj"), ("preview", "preview.png")):
            f = directory / filename
            if f.is_file():
                exports[key] = filename
        view = dict(project)
        view["exports"] = exports
        view["dir"] = str(directory)
        return view

    def projects(self) -> list[dict[str, Any]]:
        base = self._base_dir()
        if not base.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for child in sorted(base.iterdir()):
            if not child.is_dir():
                continue
            meta = child / "project.json"
            if not meta.is_file():
                continue
            try:
                raw = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            if not isinstance(raw, dict):
                continue
            view = self._project_view(raw)
            out.append({
                "project_id": view["project_id"],
                "title": view.get("title") or view.get("prompt") or "",
                "status": view.get("status"),
                "updated_at": view.get("updated_at"),
                "exports": view.get("exports"),
            })
        return out

    def preview_path(self, project_id: str) -> Path:
        directory = self._project_dir(project_id)
        preview = (directory / "preview.png").resolve()
        base = self._base_dir().resolve()
        try:
            preview.relative_to(base)
        except ValueError as exc:
            raise Ai3dError("预览路径越界，已拒绝") from exc
        if not preview.is_file():
            raise Ai3dError("预览图不存在")
        return preview

    # ----------------------------------------------------------- execution
    @staticmethod
    def _runner_script() -> str:
        """受信任收尾脚本：在隔离命名空间执行生成脚本，再补全相机 / 灯光 / 渲染 / 导出。"""

        return _SAFE_INTERPRETER_SOURCE + (
            "\nimport bpy  # trusted runner\n"
            "import math\n"
            "import sys\n"
            "from pathlib import Path\n"
            "\n"
            "argv = sys.argv\n"
            "project_dir = Path(argv[argv.index('--') + 1])\n"
            "script_path = project_dir / 'generated_script.py'\n"
            "import mathutils\n"
            "# 受信任清理：从空白场景开始，生成的脚本无需也不允许执行删除操作。\n"
            "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
            "code = script_path.read_text(encoding='utf-8')\n"
            "# 受限 AST 解释执行：不调用 exec/eval，不暴露 builtins。\n"
            "_run_safe_script(code)\n"
            "\n"
            "# ---- trusted tail ----\n"
            "scene = bpy.context.scene\n"
            "if not bpy.data.objects:\n"
            "    bpy.ops.mesh.primitive_cube_add(size=2)\n"
            "# 计算网格包围盒，供自动相机与灯光对准目标。\n"
            "mesh_objects = [o for o in scene.objects if o.type == 'MESH']\n"
            "min_v = mathutils.Vector((1e9, 1e9, 1e9))\n"
            "max_v = mathutils.Vector((-1e9, -1e9, -1e9))\n"
            "for obj in mesh_objects:\n"
            "    for corner in obj.bound_box:\n"
            "        world_corner = obj.matrix_world @ mathutils.Vector(corner)\n"
            "        min_v.x = min(min_v.x, world_corner.x)\n"
            "        min_v.y = min(min_v.y, world_corner.y)\n"
            "        min_v.z = min(min_v.z, world_corner.z)\n"
            "        max_v.x = max(max_v.x, world_corner.x)\n"
            "        max_v.y = max(max_v.y, world_corner.y)\n"
            "        max_v.z = max(max_v.z, world_corner.z)\n"
            "if not mesh_objects:\n"
            "    min_v = mathutils.Vector((-1.0, -1.0, 0.0))\n"
            "    max_v = mathutils.Vector((1.0, 1.0, 2.0))\n"
            "center = (min_v + max_v) * 0.5\n"
            "extent = max((max_v - min_v).length, 0.5)\n"
            "if not bpy.data.cameras:\n"
            "    cam_data = bpy.data.cameras.new('Camera')\n"
            "    cam_data.lens = 50\n"
            "    cam = bpy.data.objects.new('Camera', cam_data)\n"
            "    scene.collection.objects.link(cam)\n"
            "    cam.location = center + mathutils.Vector((extent * 1.1, -extent * 1.6, extent * 0.85))\n"
            "    cam.rotation_euler = (center - cam.location).to_track_quat('-Z', 'Y').to_euler()\n"
            "    scene.camera = cam\n"
            "elif scene.camera is None:\n"
            "    scene.camera = next((o for o in scene.objects if o.type == 'CAMERA'), None)\n"
            "if not bpy.data.lights:\n"
            "    key_data = bpy.data.lights.new('Key_Light', type='AREA')\n"
            "    key_data.energy = 900.0\n"
            "    key_data.shape = 'DISK'\n"
            "    key_data.size = max(extent * 2.0, 2.0)\n"
            "    key = bpy.data.objects.new('Key_Light', key_data)\n"
            "    scene.collection.objects.link(key)\n"
            "    key.location = center + mathutils.Vector((extent * 1.8, -extent * 2.2, extent * 2.2))\n"
            "    key.rotation_euler = (center - key.location).to_track_quat('-Z', 'Y').to_euler()\n"
            "    fill_data = bpy.data.lights.new('Fill_Light', type='SUN')\n"
            "    fill_data.energy = 1.5\n"
            "    fill = bpy.data.objects.new('Fill_Light', fill_data)\n"
            "    scene.collection.objects.link(fill)\n"
            "    fill.rotation_euler = (0.9, 0.2, -0.7)\n"
            "if scene.world is None:\n"
            "    scene.world = bpy.data.worlds.new('World')\n"
            "scene.world.use_nodes = True\n"
            "background = scene.world.node_tree.nodes.get('Background')\n"
            "if background is not None:\n"
            "    background.inputs[0].default_value = (0.018, 0.022, 0.03, 1.0)\n"
            "    background.inputs[1].default_value = 1.0\n"
            "scene.render.resolution_x = 640\n"
            "scene.render.resolution_y = 480\n"
            "for engine in ('BLENDER_EEVEE_NEXT', 'BLENDER_EEVEE', 'BLENDER_WORKBENCH'):\n"
            "    try:\n"
            "        scene.render.engine = engine\n"
            "        break\n"
            "    except Exception:\n"
            "        continue\n"
            "scene.render.filepath = str(project_dir / 'preview.png')\n"
            "bpy.ops.render.render(write_still=True)\n"
            "bpy.ops.wm.save_as_mainfile(filepath=str(project_dir / 'model.blend'))\n"
            "try:\n"
            "    bpy.ops.export_scene.gltf(filepath=str(project_dir / 'model.glb'), export_format='GLB')\n"
            "except Exception as exc:\n"
            "    print('GLB export warning:', exc)\n"
            "try:\n"
            "    bpy.ops.export_scene.obj(filepath=str(project_dir / 'model.obj'))\n"
            "except Exception as exc:\n"
            "    print('OBJ export fallback:', exc)\n"
            "\n"
            "obj_path = project_dir / 'model.obj'\n"
            "if not obj_path.is_file() or obj_path.stat().st_size == 0:\n"
            "    with open(obj_path, 'w', encoding='utf-8') as handle:\n"
            "        handle.write('# Local AI Hub OBJ export\\n')\n"
            "        offset = 1\n"
            "        for obj in bpy.context.scene.objects:\n"
            "            if obj.type != 'MESH' or obj.data is None:\n"
            "                continue\n"
            "            matrix = obj.matrix_world\n"
            "            for vert in obj.data.vertices:\n"
            "                co = matrix @ vert.co\n"
            "                handle.write(f'v {co.x:.6f} {co.y:.6f} {co.z:.6f}\\n')\n"
            "            for poly in obj.data.polygons:\n"
            "                ids = ' '.join(str(offset + int(i)) for i in poly.vertices)\n"
            "                handle.write(f'f {ids}\\n')\n"
            "            offset += len(obj.data.vertices)\n"
            "print('AI3D_RUNNER_DONE')\n"
        )

    def _backup(self, directory: Path) -> Path | None:
        existing = [name for name in _ARTIFACTS if (directory / name).is_file()]
        if not existing:
            return None
        ts = time.strftime("%Y%m%d-%H%M%S")
        backup_dir = directory / "backups" / ts
        backup_dir.mkdir(parents=True, exist_ok=True)
        for name in existing:
            shutil.copy2(directory / name, backup_dir / name)
        self._prune_backups(directory)
        return backup_dir

    def _prune_backups(self, directory: Path) -> None:
        backups_root = directory / "backups"
        if not backups_root.is_dir():
            return
        entries = sorted((p for p in backups_root.iterdir() if p.is_dir()),
                          key=lambda p: p.name, reverse=True)
        for old in entries[MAX_BACKUPS:]:
            shutil.rmtree(old, ignore_errors=True)

    def _restore_backup(self, directory: Path, backup: Path | None) -> None:
        for name in _ARTIFACTS:
            target = directory / name
            with contextlib.suppress(OSError):
                if backup is not None and (backup / name).is_file():
                    shutil.copy2(backup / name, target)
                elif target.is_file():
                    target.unlink()

    def cancel(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            active = self._active.get(project_id)
            if active is None:
                return {"cancelled": False, "reason": "没有正在运行的任务"}
            active["event"].set()
            proc = active.get("proc")
            if proc is not None:
                self._kill_tree(proc)
        return {"cancelled": True}

    @staticmethod
    def _kill_tree(proc: subprocess.Popen[Any] | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        if os.name == "nt":
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["taskkill", "/PID", str(int(proc.pid)), "/T", "/F"],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                    **hidden_subprocess_kwargs(),
                )
        with contextlib.suppress(Exception):
            if proc.poll() is None:
                proc.kill()

    def approve(self, project_id: str, plan_id: str) -> dict[str, Any]:
        """服务端签发一次性审批令牌；执行接口只认这里保存的哈希，不信任请求体布尔。"""

        project = self._load_project(project_id)
        if project is None:
            raise Ai3dError("项目不存在")
        pending = project.get("pending_plan") or {}
        if not pending:
            raise Ai3dError("当前项目没有待执行的建模计划")
        if pending.get("plan_id") != plan_id:
            raise Ai3dError("计划 ID 与最新待审批计划不一致，请重新规划或刷新。")
        ok, reason = self._validate_script(str(pending.get("script") or ""))
        if not ok:
            raise Ai3dError(f"待执行脚本未通过安全校验：{reason}")
        token = secrets.token_urlsafe(24)
        pending["approval"] = {
            "state": "approved",
            "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "issued_at": _now_iso(),
        }
        project["pending_plan"] = pending
        project["updated_at"] = _now_iso()
        self._write_project(project)
        return {
            "project_id": project_id,
            "plan_id": plan_id,
            "approval_token": token,
            "issued_at": pending["approval"]["issued_at"],
            "one_time": True,
        }

    def execute(
        self,
        project_id: str,
        plan_id: str,
        approved: bool = False,
        cancel_event: threading.Event | None = None,
        approval_token: str | None = None,
    ) -> dict[str, Any]:
        project = self._load_project(project_id)
        if project is None:
            raise Ai3dError("项目不存在")
        pending = project.get("pending_plan") or {}
        if not pending:
            raise Ai3dError("当前项目没有待执行的建模计划")
        if pending.get("plan_id") != plan_id:
            raise Ai3dError("计划 ID 与最新待审批计划不一致，请重新规划或刷新。")
        if not approved and not approval_token:
            raise Ai3dError("执行前必须在界面上审批该建模脚本（审批令牌 approval_token）。")
        if not approval_token:
            raise Ai3dError("缺少服务端签发的审批令牌（approval_token），请重新审批该建模脚本。")
        approval = pending.get("approval") if isinstance(pending.get("approval"), dict) else {}
        expected_hash = str(approval.get("token_sha256") or "")
        provided_hash = hashlib.sha256(str(approval_token).encode("utf-8")).hexdigest()
        if approval.get("state") != "approved" or not expected_hash or not secrets.compare_digest(
            provided_hash, expected_hash
        ):
            raise Ai3dError("审批状态无效或已使用过，请重新审批该建模脚本。")

        blender = self.detect_blender()
        if not blender["available"]:
            raise Ai3dError("未检测到可用的 Blender，无法执行建模。")

        directory = self._project_dir(project_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "logs").mkdir(parents=True, exist_ok=True)

        script = pending["script"]
        ok, reason = self._validate_script(script)
        if not ok:
            raise Ai3dError(f"待执行脚本未通过安全校验：{reason}")

        # 一次性消耗审批令牌：先持久化消费状态，任何成功/失败/取消后都不能复用。
        pending["approval"] = {
            "state": "consumed",
            "consumed_at": _now_iso(),
        }
        project["pending_plan"] = pending
        project["updated_at"] = _now_iso()
        self._write_project(project)

        backup = self._backup(directory)

        # 写入生成脚本与受信任 runner（均落在项目目录内）。
        (directory / "generated_script.py").write_text(script, encoding="utf-8")
        (directory / "runner_trusted.py").write_text(self._runner_script(), encoding="utf-8")

        config = self._load_config()
        timeout = float(int(config.get("timeout") or DEFAULT_TIMEOUT))
        event = cancel_event or threading.Event()
        cmd = [
            blender["path"],
            "--background", "--factory-startup",
            "--python", str(directory / "runner_trusted.py"),
            "--", str(directory),
        ]

        project["status"] = "running"
        self._write_project(project)

        proc: subprocess.Popen[Any] | None = None
        try:
            if event.is_set():
                raise Ai3dCancelled("建模任务已被用户取消")
            proc = subprocess.Popen(
                cmd,
                cwd=str(directory),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **hidden_subprocess_kwargs(),
            )
            with self._lock:
                self._active[project_id] = {"event": event, "proc": proc}

            started = time.monotonic()
            output: list[str] = []
            assert proc.stdout is not None
            while True:
                if event.is_set():
                    self._kill_tree(proc)
                    proc.wait(timeout=10)
                    raise Ai3dCancelled("建模任务已被取消")
                if time.monotonic() - started > timeout:
                    self._kill_tree(proc)
                    proc.wait(timeout=10)
                    raise Ai3dError(f"建模执行超时（超过 {int(timeout)} 秒），已终止并恢复备份。")
                line = proc.stdout.readline()
                if line:
                    output.append(line)
                    continue
                if proc.poll() is not None:
                    break
                time.sleep(0.05)

            returncode = proc.wait()
            transcript = "".join(output)
            self._write_log(directory, transcript)

            if returncode != 0:
                raise Ai3dError(f"Blender 执行失败（退出码 {returncode}）：{self._stderr_summary(transcript)}")

            blend = directory / "model.blend"
            preview = directory / "preview.png"
            if not blend.is_file() or blend.stat().st_size == 0:
                raise Ai3dError("未生成有效的 model.blend")
            if not preview.is_file() or preview.stat().st_size == 0:
                raise Ai3dError("未生成有效的 preview.png")

            exports = {
                "blend": "model.blend",
                "preview": "preview.png",
            }
            if (directory / "model.glb").is_file():
                exports["glb"] = "model.glb"
            if (directory / "model.obj").is_file():
                exports["obj"] = "model.obj"

            project["status"] = "succeeded"
            project["exports"] = exports
            project["pending_plan"] = None
            history_entry = {
                "plan_id": pending.get("plan_id"),
                "summary": pending.get("summary"),
                "status": "succeeded",
                "created_at": pending.get("created_at"),
                "finished_at": _now_iso(),
                "exports": exports,
            }
            project["history"] = [history_entry] + (project.get("history") or [])[:MAX_HISTORY - 1]
            project["updated_at"] = _now_iso()
            self._write_project(project)
            return {
                "project_id": project_id,
                "plan_id": pending.get("plan_id"),
                "success": True,
                "status": "succeeded",
                "dir": str(directory),
                "preview": "preview.png" if preview.is_file() else None,
                "exports": exports,
                "log": self._stderr_summary(transcript),
            }

        except Ai3dCancelled:
            self._restore_backup(directory, backup)
            self._mark_finished(project, "cancelled", "任务已被取消", transcript=locals().get("output"))
            raise
        except Ai3dError:
            self._restore_backup(directory, backup)
            self._mark_finished(project, "failed", "建模执行失败", transcript=locals().get("output"))
            raise
        except Exception as exc:  # noqa: BLE001
            self._kill_tree(proc)
            self._restore_backup(directory, backup)
            self._mark_finished(
                project, "failed", f"执行异常：{exc.__class__.__name__}",
                transcript=locals().get("output"),
            )
            raise Ai3dError(f"建模执行异常：{exc.__class__.__name__}") from exc
        finally:
            with self._lock:
                self._active.pop(project_id, None)

    @staticmethod
    def _stderr_summary(transcript: Any) -> str:
        text = "".join(transcript) if isinstance(transcript, list) else str(transcript or "")
        tail = text.strip().splitlines()[-6:]
        return " / ".join(tail)[:300]

    def _write_log(self, directory: Path, transcript: str) -> None:
        log_dir = directory / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "run.log").write_text(transcript, encoding="utf-8")

    def _mark_finished(self, project: dict[str, Any], status: str, message: str, transcript: Any) -> None:
        with contextlib.suppress(Exception):
            pending_plan_id = (project.get("pending_plan") or {}).get("plan_id")
            project["status"] = status
            project["pending_plan"] = None
            project["updated_at"] = _now_iso()
            history_entry = {
                "plan_id": pending_plan_id,
                "status": status,
                "message": message,
                "finished_at": _now_iso(),
            }
            project["history"] = [history_entry] + (project.get("history") or [])[:MAX_HISTORY - 1]
            self._write_project(project)
            if transcript:
                self._write_log(self._project_dir(project["project_id"]),
                                "".join(transcript) if isinstance(transcript, list) else str(transcript))

    # ------------------------------------------------------------ config API
    def save_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise Ai3dError("配置必须是 JSON 对象")
        config = self._load_config()

        if "blender_path" in payload:
            blender_path = str(payload.get("blender_path") or "").strip()
            if blender_path:
                if not self._valid_blender_executable(blender_path):
                    raise Ai3dError("Blender 路径无效：文件不存在或文件名不是 blender.exe / blender")
                version, error = self._probe_blender_version(blender_path)
                if not version:
                    raise Ai3dError(f"指定的 Blender 无法启动：{error}")
            config["blender_path"] = blender_path

        if "model_ref" in payload:
            model_ref = str(payload.get("model_ref") or "").strip()
            if model_ref and self._resolve_model(model_ref) is None:
                raise Ai3dError("所选对话模型不在可用列表中")
            config["model_ref"] = model_ref

        if "timeout" in payload:
            raw_timeout = payload.get("timeout")
            if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, int):
                try:
                    raw_timeout = int(raw_timeout)
                except (TypeError, ValueError):
                    raise Ai3dError("超时时间必须是整数") from None
            if not MIN_TIMEOUT <= raw_timeout <= MAX_TIMEOUT:
                raise Ai3dError(f"超时时间必须在 {MIN_TIMEOUT}–{MAX_TIMEOUT} 秒之间")
            config["timeout"] = raw_timeout

        self._save_config(config)
        return self.status()

    def status(self) -> dict[str, Any]:
        models = self._available_models()
        config = self._load_config()
        selected = config.get("model_ref") or None
        if selected and self._resolve_model(selected) is None:
            selected = None
        return {
            "blender": self.detect_blender(),
            "models": models,
            "selected_model": selected,
            "projects": self.projects(),
            "config": {
                "blender_path": config.get("blender_path") or "",
                "model_ref": config.get("model_ref") or "",
                "timeout": config.get("timeout") or DEFAULT_TIMEOUT,
            },
        }
