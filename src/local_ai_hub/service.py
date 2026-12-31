"""Application service: aggregates hardware, catalog, tiers, scan and sync."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import re
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import benchmark as bench
from . import model_dir_catalog as catalog
from .app_update import (
    app_update_status as _app_update_status,
)
from .app_update import (
    check_app_update as _check_app_update,
)
from .app_update import (
    download_app_update as _download_app_update,
)
from .app_update import (
    install_app_update as _install_app_update,
)
from .catalog import ModelCatalog, is_local_only, model_family
from .config import (
    APP_NAME,
    APP_VERSION,
    AppPaths,
    LocalOverridesError,
    discover_python_exe,
    env_list,
    get_paths,
    read_local_overrides,
)
from .fsutil import atomic_write_json
from .hardware import detect_environment, detect_hardware, disk_usage_for_path, sample_live_metrics
from .online_update import (
    CatalogPoller,
    GitHubCatalogClient,
    OnlineConfig,
    OnlineUpdateError,
    effective_auto_sync,
    probe_github_catalog,
    probe_supabase_catalog,
    raw_online_config,
    resolve_online_config,
)
from .online_update import (
    update_online_config as _update_online_config,
)
from .personalized import build_personal_recommendation
from .recommendation_strategy import (
    DEFAULT_STRATEGY,
    list_strategies,
    normalize_strategy,
)
from .scanner import default_model_roots, load_scan_cache, match_catalog, save_scan_cache, scan_local
from .supabase_sync import (
    SupabaseCatalogClient,
    SupabaseError,
    apply_snapshot,
    content_digest,
    load_remote_cache,
    raw_config,
    resolve_config,
    update_config,
)
from .tiers import (
    FIT_RANK,
    TIER_ORDER,
    build_all_tiers,
    build_tier_plan,
    classify_tier_outcome,
    evaluate_model,
    launch_for_model,
    load_tiers,
)
from .upgrade_simulator import simulate_hardware_upgrade

HARDWARE_TTL = 45.0
LIVE_TTL = 1.0
ENV_TTL = 60.0
MAX_MODEL_ROOTS = 16
CATALOG_STALE_AFTER_DAYS = 180
NEW_MODEL_WINDOW_MONTHS = 6
logger = logging.getLogger("local_ai_hub.service")
_PATH_STR_KEYS = {
    "path",
    "root",
    "mount",
    "disk_mount",
    "model_disk_root",
    "models_dir",
    "config_file",
    "llama_cpp_dir",
    "comfyui_dir",
    "tools_root",
    "model_root",
    "workspace",
}
_PATH_LIST_KEYS = {
    "paths",
    "files",
    "matched_files",
    "local_paths",
    "matches",
    "roots",
    "model_roots",
    "comfyui_roots",
}
# Free-text paths are scanned token-by-token instead of with one giant regex:
# slash-delimited prose such as "图像/视频/3D" and "轻松/中等/吃力/榨干"
# must never be mistaken for POSIX mount paths, while absolute drive, UNC and
# POSIX paths (including spaces, commas, ASCII parentheses and CJK adjacency)
# are reduced to their basename. Slashes are normalized before matching.
_QUOTE_PAIRS = {'"': '"', "'": "'", "`": "`", "“": "”", "‘": "’"}
_HARD_PATH_STOPS = set("<>|;&\t\r\n，。；：、（）【】《》「」“”‘’\"'")
_USER_HOME_RE = re.compile(r"^(?:[A-Za-z]:/Users/[^/]+|/(?:Users|home)/[^/]+)$", re.IGNORECASE)
_BOUNDARY_BEFORE = r"(?<![A-Za-z0-9_:/])"
_BOUNDARY_AFTER = r"(?![A-Za-z0-9_.\-/])"


def _basename(value: str) -> str:
    cleaned = value.replace("\\", "/").rstrip("/")
    if _USER_HOME_RE.fullmatch(cleaned):
        # The last component of a user profile directory is the account name;
        # never leak it as a "basename" in redacted exports.
        return "<用户目录>"
    return cleaned.rsplit("/", 1)[-1] if cleaned else value


def _is_redactable_prefix(path: str) -> bool:
    cleaned = path.strip().replace("\\", "/").rstrip("/")
    # Drive roots ("C:/") and POSIX root ("/") carry no user-specific info and
    # replacing them early corrupts every absolute path starting with them.
    if not cleaned or cleaned == "/" or re.fullmatch(r"[A-Za-z]:", cleaned):
        return False
    return bool(_basename(path))


def _replace_known_prefixes(text: str, known_paths: tuple[str, ...]) -> str:
    result = text
    for raw_path in known_paths:
        path = raw_path.strip().replace("\\", "/").rstrip("/")
        if not _is_redactable_prefix(path) or path not in result:
            continue
        replacement = _basename(path)
        pattern = re.compile(rf"{_BOUNDARY_BEFORE}{re.escape(path)}{_BOUNDARY_AFTER}")

        def _replace(_match: re.Match[str], value: str = replacement) -> str:
            return value

        result = pattern.sub(_replace, result)
    return result


def _path_start_kind(text: str, index: int) -> str:
    """Return drive/unc/posix when a path token starts at ``index``."""

    n = len(text)
    ch = text[index]
    prev = text[index - 1] if index else ""
    if ch.isascii() and ch.isalpha() and index + 2 < n and text[index + 1] == ":" and text[index + 2] == "/":
        if prev and prev.isascii() and (prev.isalnum() or prev in "_:/\\."):
            return ""
        return "drive"
    if ch != "/":
        return ""
    if index + 1 >= n:
        return ""
    nxt = text[index + 1]
    if (nxt.isspace() or nxt in _HARD_PATH_STOPS or nxt == "/") and not text.startswith("//", index):
        return ""
    if text.startswith("//", index):
        if prev and prev.isascii() and (prev.isalnum() or prev in "_:\\."):
            return ""
        return "unc"
    # POSIX absolute paths must start at a token boundary; in particular a
    # slash after any word character (including CJK) is prose punctuation.
    if prev and (prev.isalnum() or prev in "_./:\\"):
        return ""
    return "posix"


def _space_continues_path(text: str, space_index: int) -> bool:
    n = len(text)
    j = space_index + 1
    if j >= n or text[j].isspace() or text[j] in _HARD_PATH_STOPS:
        return False
    k = j
    while k < n and not text[k].isspace() and text[k] not in _HARD_PATH_STOPS:
        k += 1
    token = text[j:k]
    if token.startswith("-"):
        return False
    if "/" in token or re.search(r"\.[A-Za-z0-9]{1,8}$", token):
        return True
    # A space inside a folder name is accepted only when a nearby path
    # segment contains a slash or file extension. Stop at command flags such
    # as ``--model`` so a path token never swallows the next CLI argument.
    m = k
    while m < n:
        while m < n and text[m] == " ":
            m += 1
        if m >= n or text[m] in "\r\n" or text[m] in _HARD_PATH_STOPS:
            return False
        seg_end = m
        while seg_end < n and not text[seg_end].isspace() and text[seg_end] not in _HARD_PATH_STOPS:
            seg_end += 1
        segment = text[m:seg_end]
        if segment.startswith("-"):
            return False
        if "/" in segment or re.search(r"\.[A-Za-z0-9]{1,8}$", segment):
            return True
        m = seg_end
    return False


def _consume_path(text: str, start: int, kind: str) -> int:
    n = len(text)
    i = start + (3 if kind == "drive" else 2 if kind == "unc" else 1)
    paren_depth = 0
    while i < n:
        ch = text[i]
        if ch in _HARD_PATH_STOPS:
            break
        if ch == " ":
            if _space_continues_path(text, i):
                i += 1
                continue
            break
        if ch == ",":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt and nxt.isascii() and (nxt.isalnum() or nxt in "._()-"):
                i += 1
                continue
            break
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth == 0:
                break
            paren_depth -= 1
        i += 1
    return i


def _redact_path_token(token: str, kind: str) -> str:
    core = token.rstrip("/")
    if kind == "drive" and re.fullmatch(r"[A-Za-z]:", core):
        return core
    if kind == "unc" and len([part for part in core.split("/") if part]) < 2:
        return token
    if kind == "posix" and (not core or core == "/"):
        return token
    return _basename(token)


def _redact_quoted_span(text: str, index: int) -> tuple[str, int] | None:
    open_q = text[index]
    close_q = _QUOTE_PAIRS.get(open_q)
    if not close_q:
        return None
    end = text.find(close_q, index + 1)
    if end == -1 or "\n" in text[index + 1 : end]:
        return None
    inner = text[index + 1 : end]
    stripped = inner.strip()
    if not stripped:
        return None
    kind = _path_start_kind(stripped, 0)
    if not kind:
        return None
    redacted = _redact_path_token(stripped, kind)
    if redacted == stripped and kind not in {"drive", "unc", "posix"}:
        return None
    leading = inner[: len(inner) - len(inner.lstrip())]
    trailing = inner[len(inner.rstrip()) :]
    return f"{open_q}{leading}{redacted}{trailing}{close_q}", end + 1


def _redact_quoted_paths(text: str, known_paths: tuple[str, ...] = ()) -> str:
    # Normalize slash direction before matching so known prefixes recorded
    # with Windows backslashes also match forward-slash prose (and vice versa).
    normalized_text = text.replace("\\", "/")
    normalized_known = tuple(path.strip().replace("\\", "/") for path in known_paths)
    result = _replace_known_prefixes(normalized_text, normalized_known)
    out: list[str] = []
    i = 0
    n = len(result)
    while i < n:
        quoted = _redact_quoted_span(result, i)
        if quoted is not None:
            rendered, next_index = quoted
            out.append(rendered)
            i = next_index
            continue
        kind = _path_start_kind(result, i)
        if kind:
            end = _consume_path(result, i, kind)
            out.append(_redact_path_token(result[i:end], kind))
            i = end
            continue
        out.append(result[i])
        i += 1
    return "".join(out)


def _redact_paths_in_text(text: str, known_paths: tuple[str, ...] = ()) -> str:
    return _redact_quoted_paths(text, known_paths)


def _collect_known_paths(value: Any, key: str | None = None, found: set[str] | None = None) -> set[str]:
    """Collect structured path values so free-text notes/launch strings can be
    prefix-redacted before falling back to the quote-aware tokenizer."""

    paths = found if found is not None else set()
    if isinstance(value, dict):
        for k, v in value.items():
            _collect_known_paths(v, k, paths)
    elif isinstance(value, list):
        if key in _PATH_LIST_KEYS:
            for item in value:
                if isinstance(item, str) and _is_redactable_prefix(item):
                    paths.add(item.strip())
        else:
            for item in value:
                _collect_known_paths(item, key, paths)
    elif isinstance(value, str) and key in _PATH_STR_KEYS and _is_redactable_prefix(value):
        paths.add(value.strip())
    return paths


def _redact_value(value: Any, key: str | None = None, path_prefixes: tuple[str, ...] | None = None) -> Any:
    if path_prefixes is None:
        path_prefixes = tuple(sorted(_collect_known_paths(value), key=len, reverse=True))
    if isinstance(value, dict):
        return {
            k: (
                None
                if k == "hostname"
                else _redact_value(
                    v, k, path_prefixes=() if k in _PATH_STR_KEYS or k in _PATH_LIST_KEYS else path_prefixes
                )
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        if key in _PATH_LIST_KEYS:
            return [_basename(item) if isinstance(item, str) else _redact_value(item, key=None) for item in value]
        return [_redact_value(item, key, path_prefixes) for item in value]
    if isinstance(value, str):
        if key in _PATH_STR_KEYS:
            return _basename(value)
        return _redact_paths_in_text(value, path_prefixes)
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _snapshot_source_type(snapshot: dict[str, Any]) -> str:
    """Classify a snapshot/cache envelope as ``supabase`` or ``github``."""

    source_type = str(snapshot.get("source_type") or "").strip().lower()
    if source_type in {"supabase", "github"}:
        return source_type
    source = str(snapshot.get("source") or "")
    if "github" in source.lower():
        return "github"
    return "supabase"


def _normalize_config_path(raw: str, *, label: str, require_exists: bool = True) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if "\x00" in text:
        raise ValueError(f"{label} 不能包含 NUL 字符")
    path = Path(text).expanduser()
    try:
        exists = path.exists()
        is_dir = path.is_dir()
    except OSError as exc:
        raise ValueError(f"{label} 无法访问: {text}（{exc}）") from exc
    if require_exists and not exists:
        raise ValueError(f"{label} 不存在: {text}")
    if exists and not is_dir:
        raise ValueError(f"{label} 不是目录: {text}")
    return str(path.resolve())


def _cutoff_month(updated_at: str, months: int = 6) -> str:
    try:
        dt = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        dt = datetime.now(UTC)
    year = dt.year
    # A 6-month inclusive window anchored at the current month covers the
    # current month plus the previous 5 months (Jul–Dec = 6 months for Dec).
    month = dt.month - max(0, months - 1)
    while month <= 0:
        month += 12
        year -= 1
    return f"{year:04d}-{month:02d}"


class OperationBusyError(RuntimeError):
    """Raised when an overlapping scan/sync request is already running."""

    def __init__(self, operation: str):
        super().__init__(f"{operation} 正在进行中，请稍后重试")
        self.operation = operation


class _MergedCatalog(ModelCatalog):
    """Core catalog plus lifecycle-only extras (used by performance/upgrade tools)."""

    def __init__(self, primary: ModelCatalog, extra_models: list[dict[str, Any]]):
        self.primary = primary
        self.catalog_file = primary.catalog_file
        base_ids = {str(m.get("id")) for m in primary.models()}
        self._extras = [dict(m) for m in extra_models if str(m.get("id")) not in base_ids]
        self._data = primary.data

    def categories(self) -> list[dict[str, Any]]:
        return self.primary.categories()

    def models(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        tier: str | None = None,
    ) -> list[dict[str, Any]]:
        base = self.primary.models(category=category, query=query, runtime=runtime, tier=tier)
        extras: list[dict[str, Any]] = []
        tokens = (query or "").strip().lower().split()
        for model in self._extras:
            if category and model.get("category") != category:
                continue
            if runtime and model.get("runtime") != runtime:
                continue
            if tier and tier not in (model.get("tier_tags") or []):
                continue
            if tokens:
                haystack = " ".join(
                    str(part)
                    for part in (
                        model.get("id"),
                        model.get("name"),
                        model.get("vendor"),
                        model.get("description"),
                        " ".join(model.get("tags") or []),
                        " ".join(model.get("capabilities") or []),
                    )
                ).lower()
                if not all(token in haystack for token in tokens):
                    continue
            extras.append(dict(model))
        return base + extras

    def get(self, model_id: str) -> dict[str, Any] | None:
        model = self.primary.get(model_id)
        if model is not None:
            return model
        for item in self._extras:
            if item.get("id") == model_id:
                return dict(item)
        return None


class HubService:
    def __init__(self, paths: AppPaths | None = None, auto_scan: bool = False, background_sync: bool = True):
        self.paths = paths or get_paths()
        try:
            self.overrides = read_local_overrides(self.paths, strict=True)
            self._overrides_error: str | None = None
        except LocalOverridesError as exc:
            logger.warning("local_overrides.json unusable (%s); using empty overrides", exc)
            self.overrides = {}
            self._overrides_error = str(exc)
        self.catalog = ModelCatalog(self.paths.catalog_file)
        self.tiers_data = load_tiers(self.paths.tiers_file)
        self._lock = threading.RLock()
        self._ops_lock = threading.Lock()
        self._active_ops: set[str] = set()
        self._hardware_probe_lock = threading.Lock()
        self._env_probe_lock = threading.Lock()
        self._live_lock = threading.Lock()
        self._hardware_cache: dict[str, Any] | None = None
        self._hardware_at = 0.0
        self._live_cache: dict[str, Any] | None = None
        self._live_at = 0.0
        self._env_cache: dict[str, Any] | None = None
        self._env_at = 0.0
        self._catalog_source = "builtin"
        self._catalog_source_type = "builtin"
        self._remote_cache_loaded = False
        self._remote_cache_key: tuple[str, int, int] | None = None
        self._remote_cache_value: dict[str, Any] | None = None
        had_scan_cache = self.paths.scan_cache_file.is_file()
        self._scan_cache: dict[str, Any] | None = load_scan_cache(self.paths.scan_cache_file)
        if had_scan_cache and self._scan_cache is None:
            # Quarantine a corrupt/outdated cache instead of rebuilding it
            # synchronously (which would block startup even with auto_scan=False).
            corrupt_path = self.paths.scan_cache_file.with_name(self.paths.scan_cache_file.name + ".corrupt")
            try:
                os.replace(self.paths.scan_cache_file, corrupt_path)
                logger.warning("quarantined corrupt scan cache to %s", corrupt_path)
            except OSError as exc:
                logger.warning("failed to quarantine corrupt scan cache: %s", exc)
        self._installed_cache: dict[str, dict[str, Any]] | None = None
        self._inventory_cache_key: tuple[Any, int] | None = None
        self._inventory_cache: dict[str, Any] | None = None
        self._tiers_cache_key: tuple[Any, ...] | None = None
        self._tiers_cache: dict[str, Any] | None = None
        self._tier_cache: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
        self._hardware_revision = 0
        self._env_revision = 0
        self._config_revision = 0
        self._last_sync_error: str | None = None
        self._auto_sync_thread: threading.Thread | None = None
        self._auto_scan_thread: threading.Thread | None = None
        self._feedback: Any | None = None
        self._poll_stop = threading.Event()
        self._poller: CatalogPoller | None = None
        self._poll_thread: threading.Thread | None = None
        self._apply_remote_cache()
        needs_startup_scan = bool(
            auto_scan
            and (not self._scan_cache or not (self._scan_cache.get("roots") or []) or self._scan_cache_stale())
        )
        if needs_startup_scan:
            # Missing, stale or root-less caches are rebuilt asynchronously,
            # never during __init__; auto_scan=False leaves the cache untouched.
            self._auto_scan_thread = threading.Thread(
                target=self._run_startup_scan,
                name="local-ai-hub-auto-scan",
                daemon=True,
            )
            self._auto_scan_thread.start()
        if background_sync:
            online_cfg: OnlineConfig | None
            poll_minutes = 0
            try:
                online_cfg = resolve_online_config(self.paths)
                poll_minutes = online_cfg.poll_minutes
            except Exception as exc:  # noqa: BLE001 - malformed settings must not block startup
                logger.warning("online update settings unusable (%s); using defaults", exc)
                online_cfg = None
            try:
                auto_sync_enabled = effective_auto_sync(self.paths, online_cfg)
            except Exception as exc:  # noqa: BLE001 - malformed settings must not block startup
                logger.warning("auto-sync settings unusable (%s); auto-sync disabled", exc)
                auto_sync_enabled = False
            if auto_sync_enabled:
                # Remote sync can take up to the HTTP timeout; never block startup.
                self._auto_sync_thread = threading.Thread(
                    target=self._run_startup_sync,
                    name="local-ai-hub-auto-sync",
                    daemon=True,
                )
                self._auto_sync_thread.start()
                if poll_minutes > 0:
                    self._start_poller(poll_minutes * 60.0)

    # ------------------------------------------------------------ feedback
    @property
    def feedback(self) -> Any:
        """Lazily created feedback center service (v0.22.0, offline-first)."""

        with self._lock:
            if self._feedback is None:
                from .feedback.service import FeedbackService

                self._feedback = FeedbackService(
                    self.paths.data_dir,
                    environment_provider=self._feedback_environment,
                )
            return self._feedback

    def _feedback_environment(self) -> dict[str, Any]:
        """Non-identifying hardware / runtime summary attached to feedback."""

        summary: dict[str, Any] = {}
        try:
            hw = self.hardware()
        except Exception:  # noqa: BLE001 - summary must never block feedback
            return summary
        if not isinstance(hw, dict):
            return summary
        gpus = hw.get("gpus")
        primary = gpus[0] if isinstance(gpus, list) and gpus and isinstance(gpus[0], dict) else {}
        if primary:
            name = str(primary.get("name") or "").strip()
            if name:
                summary["gpu"] = name
            vram = primary.get("vram_gb") or primary.get("vram_total_gb")
            if isinstance(vram, (int, float)) and not isinstance(vram, bool):
                summary["vram_gb"] = round(float(vram), 1)
        mem_raw = hw.get("memory")
        memory = mem_raw if isinstance(mem_raw, dict) else hw
        ram = memory.get("total_gb") if isinstance(memory, dict) else None
        if isinstance(ram, (int, float)) and not isinstance(ram, bool):
            summary["ram_gb"] = round(float(ram), 1)
        cpu_raw = hw.get("cpu")
        cpu = cpu_raw if isinstance(cpu_raw, dict) else {}
        cpu_name = str(cpu.get("name") or hw.get("cpu_name") or "").strip()
        if cpu_name:
            summary["cpu"] = cpu_name
        return summary

    def _scan_cache_stale(self, max_age_seconds: float = 3600.0) -> bool:
        try:
            age = time.time() - self.paths.scan_cache_file.stat().st_mtime
        except OSError:
            return True
        return age > max_age_seconds

    def _run_startup_scan(self) -> None:
        started = time.perf_counter()
        try:
            self.scan_local()
        except Exception as exc:  # noqa: BLE001 - startup scan must not crash the app
            logger.warning("startup auto-scan failed: %s", exc)
        else:
            logger.info("startup auto-scan finished in %.1f ms", (time.perf_counter() - started) * 1000)

    def wait_for_auto_scan(self, timeout: float = 5.0) -> None:
        """Wait for a background startup scan (used by tests and CLI shutdown)."""

        thread = self._auto_scan_thread
        if thread is not None:
            thread.join(timeout=max(0.0, timeout))

    def _run_startup_sync(self) -> None:
        started = time.perf_counter()
        try:
            result = self.sync_catalog()
            logger.info(
                "startup auto-sync finished in %.1f ms: status=%s updated=%s",
                (time.perf_counter() - started) * 1000,
                result.get("status"),
                result.get("updated"),
            )
        except Exception:  # noqa: BLE001 - background thread must not print traceback to users
            logger.exception("startup auto-sync crashed")

    def wait_for_auto_sync(self, timeout: float = 5.0) -> None:
        """Wait for a background startup sync (used by tests and CLI shutdown)."""

        thread = self._auto_sync_thread
        if thread is not None:
            thread.join(timeout)

    # ------------------------------------------------------------ polling
    def _start_poller(self, interval_seconds: float) -> None:
        self._stop_poller()
        self._poll_stop = threading.Event()
        poller = CatalogPoller(
            lambda: self.sync_catalog(trigger="poll"),
            interval_seconds=interval_seconds,
            log=logger,
        )
        self._poller = poller
        thread = threading.Thread(
            target=poller.run_forever,
            args=(self._poll_stop,),
            name="local-ai-hub-catalog-poll",
            daemon=True,
        )
        self._poll_thread = thread
        thread.start()
        logger.info("periodic catalog polling started (interval=%.0fs)", poller.interval_seconds)

    def _stop_poller(self) -> None:
        event = getattr(self, "_poll_stop", None)
        if event is not None:
            event.set()
        thread = getattr(self, "_poll_thread", None)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.3)
        self._poll_thread = None
        self._poller = None

    def stop_polling(self) -> None:
        """Stop the background catalog polling thread (idempotent)."""

        self._stop_poller()

    def polling_status(self) -> dict[str, Any]:
        poller = self._poller
        thread = self._poll_thread
        snap = poller.snapshot() if poller is not None else {}
        return {"running": bool(thread is not None and thread.is_alive()), **snap}

    def _reconfigure_polling(self) -> None:
        """Apply poll interval / auto-sync changes without restarting the app."""

        try:
            cfg = resolve_online_config(self.paths)
            auto_sync = effective_auto_sync(self.paths, cfg)
        except Exception as exc:  # noqa: BLE001 - broken settings must not crash a save
            logger.warning("cannot reconfigure catalog polling: %s", exc)
            return
        if not auto_sync or cfg.poll_minutes <= 0:
            self._stop_poller()
            return
        interval = cfg.poll_minutes * 60.0
        running = self._poll_thread is not None and self._poll_thread.is_alive()
        if running and self._poller is not None and abs(self._poller.interval_seconds - interval) < 1e-6:
            return
        self._start_poller(interval)

    @contextlib.contextmanager
    def _operation(self, name: str):
        with self._ops_lock:
            if name in self._active_ops:
                raise OperationBusyError(name)
            self._active_ops.add(name)
        try:
            yield
        finally:
            with self._ops_lock:
                self._active_ops.discard(name)

    def _launch_context(self) -> dict[str, str]:
        """Paths used to resolve launch placeholders without hardcoded drives."""

        context: dict[str, str] = {"platform": "windows" if os.name == "nt" else "posix"}
        roots = self._configured_root_candidates()
        if roots:
            context["model_root"] = str(roots[0])
        env_map = {
            "tools_root": ("LAH_TOOLS_ROOT", "tools_root"),
            "llama_cpp_dir": ("LLAMA_CPP_DIR", "llama_cpp_dir"),
            "comfyui_dir": ("COMFYUI_DIR", "comfyui_dir"),
        }
        for key, (env_name, override_key) in env_map.items():
            value = os.environ.get(env_name) or self.overrides.get(override_key)
            if isinstance(value, str) and value.strip():
                context[key] = value.strip()
        try:
            for tool in self.environment().get("tools") or []:
                path = tool.get("path")
                if not isinstance(path, str) or not path.strip():
                    continue
                if tool.get("id") == "comfyui":
                    context.setdefault("comfyui_dir", path)
                elif tool.get("id") == "llama.cpp":
                    context.setdefault("llama_cpp_dir", path)
        except Exception as exc:  # noqa: BLE001 - environment probing is best-effort
            logger.warning("environment probe failed while resolving launch paths: %s", exc)
        found_python, _python_source = discover_python_exe(self.overrides)
        context["python"] = found_python or "python"
        if not found_python:
            context["python_missing"] = "1"
        return context

    # ------------------------------------------------------------- lifecycle
    def _invalidate_derived_caches(self) -> None:
        with self._lock:
            self._installed_cache = None
            self._inventory_cache_key = None
            self._inventory_cache = None
            self._tiers_cache_key = None
            self._tiers_cache = None
            self._tier_cache.clear()

    def _apply_remote_cache(self) -> None:
        """Restore the last applied remote snapshot on startup.

        Priority policy (mirrors ``apply_snapshot`` / ``publish_catalog``):
        * Newer remote version than the built-in catalog -> remote wins.
        * Same version but different catalog facts (``content_digest`` of
          models/categories) -> the validated cache is a same-version content
          refresh that was already synced and must win over built-in facts so
          it survives restart.  Identical digest -> no-op (built-in stays).
        * Older remote version -> never overwrites the built-in/current catalog.
        * Caches that fail ``load_remote_cache`` validation (invalid payload,
          version mismatch, digest mismatch) are ignored entirely.
        Restoring never rewrites remote_catalog.json (``persist_cache=False``).
        """

        cache = self._load_remote_cache_cached()
        if not cache:
            return
        cache_version = int(cache.get("version") or 0)
        payload = cache.get("payload")
        same_version_newer_facts = (
            cache_version == self.catalog.version
            and isinstance(payload, dict)
            and content_digest(payload) != content_digest(self.catalog.data)
        )
        if (cache_version > self.catalog.version or same_version_newer_facts) and apply_snapshot(
            self.catalog, self.paths, cache, force=True, persist_cache=False
        ).get("updated"):
            self._catalog_source = "remote"
            self._catalog_source_type = _snapshot_source_type(cache)
            self._invalidate_derived_caches()

    def _invalidate_remote_cache(self) -> None:
        with self._lock:
            self._remote_cache_loaded = False
            self._remote_cache_key = None
            self._remote_cache_value = None

    def _load_remote_cache_cached(self) -> dict[str, Any] | None:
        """Read and validate remote_catalog.json only when its stat signature changes."""

        try:
            stat = self.paths.remote_catalog_file.stat()
        except OSError:
            key: tuple[str, int, int] = ("missing", 0, 0)
        else:
            key = ("file", stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if self._remote_cache_loaded and key == self._remote_cache_key:
                return copy.deepcopy(self._remote_cache_value)
        cache = load_remote_cache(self.paths)
        with self._lock:
            self._remote_cache_loaded = True
            self._remote_cache_key = key
            self._remote_cache_value = copy.deepcopy(cache) if cache is not None else None
        return copy.deepcopy(cache)

    # -------------------------------------------------------------- hardware
    def _configured_root_candidates(self) -> list[Path]:
        """Explicitly configured roots, even when they don't exist yet."""

        explicit = env_list("LAH_MODEL_ROOTS")
        if not explicit and isinstance(self.overrides.get("model_roots"), list):
            explicit = [str(p) for p in self.overrides["model_roots"] if isinstance(p, str) and p.strip()]
        roots = [Path(p).expanduser() for p in explicit]
        env_comfy = os.environ.get("COMFYUI_MODELS_DIR")
        if env_comfy:
            roots.append(Path(env_comfy).expanduser())
        elif isinstance(self.overrides.get("comfyui_dir"), str) and self.overrides["comfyui_dir"].strip():
            comfy = Path(self.overrides["comfyui_dir"]).expanduser()
            roots.append(comfy / "models" if (comfy / "models").is_dir() else comfy)
        return roots

    def _attach_model_disk(self, snap: dict[str, Any]) -> dict[str, Any]:
        """Record the volume that actually backs the configured model roots.

        Explicit roots are resolved by drive anchor even if the directory does
        not exist yet. Without any configured root, use the user's home drive
        before falling back to the machine's largest free volume.
        """

        disks = snap.get("disks") or []
        for root in self._configured_root_candidates():
            info = disk_usage_for_path(root, disks)
            if info and info.get("free_gb") is not None:
                snap["model_disk"] = info
                snap["model_disk_source"] = "configured_root"
                snap["model_disk_root"] = str(root)
                snap["model_disk_note"] = f"判定基于 {info.get('mount') or '未知盘'}（模型根目录 {root}）"
                return snap
        home = Path.home()
        info = disk_usage_for_path(home, disks)
        if info and info.get("free_gb") is not None:
            snap["model_disk"] = info
            snap["model_disk_source"] = "home"
            snap["model_disk_root"] = str(home)
            snap["model_disk_note"] = f"未配置模型目录，暂用用户目录所在盘（判定基于 {info.get('mount') or '未知盘'}）"
            return snap
        data_disk = snap.get("data_disk")
        if isinstance(data_disk, dict) and data_disk.get("free_gb") is not None:
            snap["model_disk"] = data_disk
            snap["model_disk_source"] = "largest_free_fallback"
            snap["model_disk_note"] = f"未配置模型目录，暂用最大空闲盘（判定基于 {data_disk.get('mount') or '未知盘'}）"
        return snap

    def hardware(self, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not refresh and self._hardware_cache and now - self._hardware_at < HARDWARE_TTL:
                return copy.deepcopy(self._hardware_cache)
        # Single-flight: the expensive probe runs outside the main lock, but
        # concurrent first-screen callers wait for one probe instead of each
        # spawning nvidia-smi / PowerShell.
        with self._hardware_probe_lock:
            now = time.monotonic()
            with self._lock:
                if not refresh and self._hardware_cache and now - self._hardware_at < HARDWARE_TTL:
                    return copy.deepcopy(self._hardware_cache)
            snap = self._attach_model_disk(detect_hardware())
            advice = build_personal_recommendation(snap)
            snap["personalized"] = advice
            self._sync_personalized_fields(snap, advice)
            with self._lock:
                self._hardware_cache = snap
                self._hardware_at = time.monotonic()
                self._hardware_revision += 1
                return copy.deepcopy(snap)

    def _sync_personalized_fields(self, snap: dict[str, Any], advice: dict[str, Any]) -> None:
        """Keep profile/accelerator display fields in sync with the personalized advice.

        The real detector already fills these from the GPU catalog; this also
        covers cached/legacy snapshots and synthetic hardware used by tests.
        """

        detected = advice.get("detected") or {}
        line = str(advice.get("detected_line") or detected.get("summary") or "")
        profile = snap.get("profile")
        if isinstance(profile, dict):
            if line:
                profile["detected_line"] = line
            field_map = {
                "gpu_name": "gpu_name",
                "gpu_model": "gpu_model",
                "architecture": "architecture",
                "gpu_type": "gpu_type",
                "backend": "active_backend",
                "catalog_backend": "catalog_backend",
                "backend_label": "backend_label",
            }
            for key, src in field_map.items():
                if not profile.get(key) and detected.get(src):
                    profile[key] = detected[src]
        accelerator = snap.get("accelerator")
        if isinstance(accelerator, dict):
            for key in ("gpu_id", "gpu_model", "architecture", "gpu_type", "catalog_backend", "backend_label"):
                if not accelerator.get(key) and detected.get(key):
                    accelerator[key] = detected[key]

    def live_hardware(self, refresh: bool = False) -> dict[str, Any]:
        """Fast live telemetry (free VRAM / free RAM) with a ~1s cache.

        The full :meth:`hardware` snapshot is cached for 45 seconds because it
        probes disks, CPU model and the toolchain. This lighter overlay polls
        only one ``nvidia-smi`` CSV query plus RAM usage and writes the fresh
        numbers back into the cached snapshot so any page reload within the
        long TTL still sees current pressure. The hardware revision is left
        untouched so expensive derived caches (tiers) are not invalidated on
        every poll.
        """

        now = time.monotonic()
        with self._live_lock:
            if not refresh and self._live_cache is not None and now - self._live_at < LIVE_TTL:
                return copy.deepcopy(self._live_cache)
            metrics = sample_live_metrics()
            with self._lock:
                snap = self._hardware_cache
                if snap is not None:
                    mem = metrics.get("memory") or {}
                    if float(mem.get("total_gb") or 0.0) > 0:
                        snap["memory"] = copy.deepcopy(mem)
                    live_gpus = metrics.get("gpus") or []
                    primary = metrics.get("gpu")
                    if live_gpus:
                        by_index = {g.get("index"): g for g in live_gpus if isinstance(g, dict)}
                        for gpu in snap.get("gpus") or []:
                            live = by_index.get(gpu.get("index"))
                            if live is None:
                                continue
                            for key in (
                                "vram_total_gb",
                                "vram_free_gb",
                                "vram_used_gb",
                                "vram_utilization_percent",
                                "utilization_percent",
                                "temperature_c",
                            ):
                                if live.get(key) is not None:
                                    gpu[key] = live[key]
                        acc = snap.setdefault("accelerator", {})
                        if isinstance(primary, dict):
                            if primary.get("vram_free_gb") is not None:
                                acc["vram_free_gb"] = primary["vram_free_gb"]
                            if primary.get("vram_total_gb"):
                                acc["vram_total_gb"] = primary["vram_total_gb"]
                            if primary.get("vram_utilization_percent") is not None:
                                acc["vram_utilization_percent"] = primary["vram_utilization_percent"]
                    cpu_usage = metrics.get("cpu_usage_percent")
                    if cpu_usage is not None:
                        snap.setdefault("cpu", {})["usage_percent"] = cpu_usage
                    snap["live_captured_at"] = metrics.get("captured_at")
                    if isinstance(snap, dict):
                        advice = build_personal_recommendation(snap)
                        snap["personalized"] = advice
                        self._sync_personalized_fields(snap, advice)
            self._live_cache = copy.deepcopy(metrics)
            self._live_at = time.monotonic()
            return copy.deepcopy(metrics)

    def environment(self, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if not refresh and self._env_cache and now - self._env_at < ENV_TTL:
                return copy.deepcopy(self._env_cache)
        with self._env_probe_lock:
            now = time.monotonic()
            with self._lock:
                if not refresh and self._env_cache and now - self._env_at < ENV_TTL:
                    return copy.deepcopy(self._env_cache)
            acc = self.hardware().get("accelerator")
            env = detect_environment(gpu=acc, overrides=self.overrides)
            with self._lock:
                self._env_cache = env
                self._env_at = time.monotonic()
                self._env_revision += 1
                return copy.deepcopy(env)

    # ------------------------------------------------------------------ scan
    def configured_roots(self) -> list[str]:
        return [root["path"] for root in default_model_roots(self.overrides)]

    def roots_status(self) -> dict[str, Any]:
        """Raw configurable roots plus the effective scan roots and env locks."""

        raw_roots = self.overrides.get("model_roots")
        model_roots = (
            [str(item) for item in raw_roots if isinstance(item, str) and item.strip()]
            if isinstance(raw_roots, list)
            else []
        )
        env_locks = []
        for env_name in ("LAH_MODEL_ROOTS", "COMFYUI_DIR", "LLAMA_CPP_DIR", "LAH_TOOLS_ROOT"):
            if os.environ.get(env_name):
                env_locks.append(env_name)
        return {
            "model_roots": model_roots,
            "comfyui_dir": str(self.overrides.get("comfyui_dir") or ""),
            "llama_cpp_dir": str(self.overrides.get("llama_cpp_dir") or ""),
            "tools_root": str(self.overrides.get("tools_root") or ""),
            "effective_roots": self.configured_roots(),
            "config_file": str(self.paths.local_overrides_file),
            "env_locks": env_locks,
            "config_error": self._overrides_error,
        }

    def update_roots_config(
        self,
        model_roots: list[str] | None = None,
        comfyui_dir: str | None = None,
        llama_cpp_dir: str | None = None,
        tools_root: str | None = None,
        rescan: bool = True,
    ) -> dict[str, Any]:
        """Persist local_overrides.json, hot-reload it and optionally rescan."""

        updates: dict[str, Any] = {}
        if model_roots is not None:
            if len(model_roots) > MAX_MODEL_ROOTS:
                raise ValueError(f"模型根目录最多 {MAX_MODEL_ROOTS} 个")
            cleaned: list[str] = []
            for raw in model_roots:
                if not isinstance(raw, str):
                    raise ValueError("模型根目录必须是字符串列表")
                normalized = _normalize_config_path(raw, label="模型根目录")
                if normalized and normalized not in cleaned:
                    cleaned.append(normalized)
            updates["model_roots"] = cleaned
        for key, value, label in (
            ("comfyui_dir", comfyui_dir, "ComfyUI 目录"),
            ("llama_cpp_dir", llama_cpp_dir, "llama.cpp 目录"),
            ("tools_root", tools_root, "工具根目录"),
        ):
            if value is not None:
                updates[key] = _normalize_config_path(value, label=label)
        if rescan:
            # Reserve the scan slot before touching the config file: if a scan
            # is already running, return 409 without partially persisting roots.
            with self._operation("scan"):
                status = self._persist_roots_config(updates)
                inventory = self._scan_local()
                status["scan"] = self._inventory_summary(inventory)
                return status
        return self._persist_roots_config(updates)

    def _persist_roots_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = read_local_overrides(self.paths, strict=True)
            for key, value in updates.items():
                if isinstance(value, str) and not value:
                    data.pop(key, None)
                else:
                    data[key] = value
            atomic_write_json(self.paths.local_overrides_file, data)
            self.overrides = data
            self._overrides_error = None
            self._config_revision += 1
            self._env_cache = None
            self._env_at = 0.0
            if self._hardware_cache is not None:
                for key in ("model_disk", "model_disk_source", "model_disk_root", "model_disk_note"):
                    self._hardware_cache.pop(key, None)
                self._attach_model_disk(self._hardware_cache)
            self._invalidate_derived_caches()
        status = self.roots_status()
        logger.info("roots configuration updated: %s", ", ".join(sorted(updates)) or "no changes")
        return status

    def _inventory_summary(self, inventory: dict[str, Any]) -> dict[str, Any]:
        return {
            "scanned_at": inventory.get("scanned_at"),
            "count": inventory.get("count"),
            "total_size_gb": inventory.get("total_size_gb"),
            "installed_count": len(inventory.get("installed_models") or []),
            "never_scanned": bool(inventory.get("never_scanned")),
            "truncated": bool(inventory.get("truncated")),
            "truncated_reason": inventory.get("truncated_reason"),
            "timed_out": bool(inventory.get("timed_out")),
            "errors": list(inventory.get("errors") or []),
        }

    def _inventory_from_scan(
        self,
        scan: dict[str, Any],
        matched: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        matched = matched or match_catalog(self.catalog.models(), scan, overrides=self.overrides)
        deduped_installed: dict[str, dict[str, Any]] = {}
        for item in matched["installed"].values():
            model_id = str(item.get("model_id") or item.get("id") or "")
            model = self.catalog.get(model_id) or {}
            family = model_family(model) if model else model_id
            deduped_installed.setdefault(family, item)
        items = scan.get("items") or []
        # Count once from the item list via the shared catalog helper so the
        # inventory ``count`` and ``by_category`` breakdown can never drift
        # apart (e.g. after a stale cache is merged in).
        by_category = catalog.build_category_stats(items)
        return {
            **{k: v for k, v in scan.items() if k not in {"items", "by_category", "asset_stats"}},
            "count": scan.get("count", len(items)),
            "by_category": by_category,
            "asset_stats": catalog.asset_stats(items),
            "items": items,
            "installed_models": list(deduped_installed.values()),
            "installed_families": sorted(deduped_installed),
            "unmatched_count": len(matched["unmatched"]),
            "unmatched": matched["unmatched"][:50],
        }

    def scan_local(self, roots: list[str] | None = None, persist: bool = True) -> dict[str, Any]:
        with self._operation("scan"):
            return self._scan_local(roots=roots, persist=persist)

    def _scan_local(self, roots: list[str] | None = None, persist: bool = True) -> dict[str, Any]:
        started = time.perf_counter()
        scan = (
            scan_local(roots=roots, overrides=self.overrides)
            if roots is not None
            else scan_local(overrides=self.overrides)
        )
        if roots is not None and not persist:
            # HTTP partial scans are read-only previews: never replace the full
            # scan cache (global overview/tier planning depends on it). The CLI
            # explicitly persists partial scans.
            inventory = self._inventory_from_scan(scan)
            logger.info(
                "partial local scan finished in %.1f ms: roots=%d items=%d truncated=%s timed_out=%s",
                (time.perf_counter() - started) * 1000,
                len(scan.get("roots") or []),
                scan.get("count", 0),
                scan.get("truncated"),
                scan.get("timed_out"),
            )
            return inventory
        with self._lock:
            if persist:
                save_scan_cache(scan, self.paths.scan_cache_file)
            self._scan_cache = scan
            self._invalidate_derived_caches()
        inventory = self.local_inventory()
        logger.info(
            "local scan finished in %.1f ms: roots=%d items=%d errors=%d truncated=%s timed_out=%s",
            (time.perf_counter() - started) * 1000,
            len(scan.get("roots") or []),
            scan.get("count", 0),
            len(scan.get("errors") or []),
            scan.get("truncated"),
            scan.get("timed_out"),
        )
        return inventory

    def local_inventory(self, include_items: bool = True) -> dict[str, Any]:
        scan = self._scan_cache or {
            "scanned_at": None,
            "duration_ms": 0.0,
            "roots": [],
            "count": 0,
            "total_size_gb": 0.0,
            "by_category": {},
            "asset_stats": {"total": 0, "by_category": {}},
            "items": [],
            "errors": [],
            "never_scanned": True,
        }
        cache_key = (scan.get("scanned_at"), self.catalog.version)
        with self._lock:
            if self._inventory_cache_key == cache_key and self._inventory_cache is not None:
                if include_items:
                    return copy.deepcopy(self._inventory_cache)
                return {key: copy.deepcopy(value) for key, value in self._inventory_cache.items() if key != "items"}
            matched = match_catalog(self.catalog.models(), scan, overrides=self.overrides)
            inventory = self._inventory_from_scan(scan, matched)
            self._installed_cache = matched["installed"]
            self._inventory_cache_key = cache_key
            self._inventory_cache = inventory
            if include_items:
                return copy.deepcopy(inventory)
            return {key: copy.deepcopy(value) for key, value in inventory.items() if key != "items"}

    def installed_map(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._installed_cache is None:
                scan = self._scan_cache or {"items": []}
                self._installed_cache = match_catalog(self.catalog.models(), scan, overrides=self.overrides)[
                    "installed"
                ]
            return self._installed_cache

    # ------------------------------------------------------------------ tiers
    def _installed_signature(self) -> tuple[tuple[str, Any], ...]:
        installed = self.installed_map()
        return tuple(sorted((str(mid), info.get("local_size_gb")) for mid, info in installed.items()))

    def _tiers_cache_token(self, hardware: dict[str, Any], strategy: str = DEFAULT_STRATEGY) -> tuple[Any, ...]:
        scan = self._scan_cache or {}
        return (
            self.catalog.version,
            self.catalog.updated_at,
            hardware.get("captured_at"),
            self._hardware_revision,
            scan.get("scanned_at"),
            self._config_revision,
            self._env_revision,
            self._installed_signature(),
            normalize_strategy(strategy),
        )

    def tiers(self, strategy: str | None = None) -> dict[str, Any]:
        strategy_id = normalize_strategy(strategy)
        hw = self.hardware()
        # Resolve launch context (and warm the environment probe) before the
        # cache token is computed; environment probing bumps _env_revision, so
        # computing the token first caused an extra full tier rebuild on the
        # first screen.
        context = self._launch_context()
        token = self._tiers_cache_token(hw, strategy_id)
        with self._lock:
            if self._tiers_cache is not None and self._tiers_cache_key == token:
                return copy.deepcopy(self._tiers_cache)
        plan = build_all_tiers(
            self.tiers_data,
            hw,
            self.catalog,
            installed=self.installed_map(),
            launch_context=context,
            strategy=strategy_id,
        )
        advice = hw.get("personalized") or build_personal_recommendation(hw)
        plan["personalized"] = advice
        plan["recommended_tier"] = advice.get("legacy_tier")
        with self._lock:
            # Recheck under the lock before publishing: a concurrent refresh
            # may have changed config/env while we were building.
            if self._tiers_cache_token(hw, strategy_id) == token:
                self._tiers_cache = plan
                self._tiers_cache_key = token
                self._tier_cache.clear()
            return copy.deepcopy(plan)

    def tier(self, tier_id: str, strategy: str | None = None) -> dict[str, Any]:
        if tier_id not in TIER_ORDER:
            raise KeyError(f"Unknown tier: {tier_id}")
        strategy_id = normalize_strategy(strategy)
        hw = self.hardware()
        context = self._launch_context()
        token = self._tiers_cache_token(hw, strategy_id)
        cache_key = f"{strategy_id}:{tier_id}"
        with self._lock:
            cached = self._tier_cache.get(cache_key)
            if cached is not None and cached[0] == token:
                return copy.deepcopy(cached[1])
            # Backwards-compatible cache bucket for the default strategy.
            if strategy_id == DEFAULT_STRATEGY:
                legacy = self._tier_cache.get(tier_id)
                if legacy is not None and legacy[0] == token:
                    return copy.deepcopy(legacy[1])
        tier_cfg = next(t for t in self.tiers_data["tiers"] if t["id"] == tier_id)
        plan = build_tier_plan(
            tier_cfg,
            hw,
            self.catalog,
            installed=self.installed_map(),
            launch_context=context,
            strategy=strategy_id,
        )
        plan["personalized"] = hw.get("personalized") or build_personal_recommendation(hw)
        with self._lock:
            cached = self._tier_cache.get(cache_key)
            if cached is not None and cached[0] == token:
                return copy.deepcopy(cached[1])
            if self._tiers_cache_token(hw, strategy_id) == token:
                self._tier_cache[cache_key] = (token, plan)
                if strategy_id == DEFAULT_STRATEGY:
                    # Existing tests / callers look up ``_tier_cache[tier_id]``.
                    self._tier_cache[tier_id] = (token, plan)
            return copy.deepcopy(plan)

    # ------------------------------------------------- performance & upgrade
    def recommendation_strategies(self) -> dict[str, Any]:
        return {"default": DEFAULT_STRATEGY, "strategies": list_strategies()}

    def _lifecycle_extra_models(self) -> list[dict[str, Any]]:
        """Load the 47-model lifecycle catalog so performance tools see all models."""

        try:
            from .lifecycle.config import AppPaths as LifecyclePaths

            catalog_file = LifecyclePaths.resolve(data_dir=self.paths.data_dir).catalog_file
            raw = json.loads(catalog_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - optional extras must never break the page
            logger.debug("lifecycle catalog unavailable for performance tools: %s", exc)
            return []
        items = raw.get("models") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        return [dict(item) for item in items if isinstance(item, dict) and item.get("id")]

    def _merged_catalog(self) -> ModelCatalog:
        extra = self._lifecycle_extra_models()
        if not extra:
            return self.catalog
        return _MergedCatalog(self.catalog, extra)

    def _resolve_model(self, model_id: str) -> dict[str, Any] | None:
        model = self.catalog.get(model_id)
        if model is not None:
            return model
        for item in self._lifecycle_extra_models():
            if str(item.get("id") or "") == model_id:
                return item
        return None

    def _benchmarks_path(self) -> Path:
        return self.paths.data_dir / bench.BENCHMARK_FILENAME

    def benchmark_records(self) -> list[dict[str, Any]]:
        return bench.load_benchmarks(self._benchmarks_path())

    def performance_for_model(
        self,
        model: dict[str, Any],
        installed: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hw = self.hardware()
        fingerprint = bench.hardware_fingerprint(hw)
        record = bench.latest_benchmark(self.benchmark_records(), str(model.get("id") or ""), fingerprint)
        return bench.estimate_performance(model, hw, benchmark=record)

    def vram_breakdown_for_model(self, model_id: str) -> dict[str, Any]:
        model = self._resolve_model(model_id)
        if model is None:
            raise KeyError(f"Unknown model: {model_id}")
        hw = self.hardware()
        local = self.installed_map().get(model_id) or {}
        tier_results: list[dict[str, Any]] = []
        fit: dict[str, Any] = {}
        for tier_cfg in self.tiers_data["tiers"]:
            tier_fit = evaluate_model(model, hw, tier_cfg, installed=local)
            outcome = classify_tier_outcome(tier_fit)
            tier_results.append(
                {
                    "tier_id": str(tier_cfg.get("id") or ""),
                    "tier_name": str(tier_cfg.get("name") or tier_cfg.get("id") or ""),
                    "tier_color": str(tier_cfg.get("color") or ""),
                    "fit": str(tier_fit.get("fit") or ""),
                    "fit_label": str(tier_fit.get("fit_label") or ""),
                    "usable": bool(tier_fit.get("usable")),
                    "required_gb": float(tier_fit.get("required_gb") or 0.0),
                    "vram_cap_gb": float(tier_fit.get("vram_cap_gb") or 0.0),
                    "usable_memory_gb": float(tier_fit.get("usable_memory_gb") or 0.0),
                    "tier_size_cap_gb": tier_fit.get("tier_size_cap_gb"),
                    "cpu_only": bool(tier_fit.get("cpu_only")),
                    "fit_reason_code": str(tier_fit.get("fit_reason_code") or ""),
                    "fit_reason_label": str(tier_fit.get("fit_reason_label") or ""),
                    "current_status": str(tier_fit.get("current_status") or ""),
                    "current_status_label": str(tier_fit.get("current_status_label") or ""),
                    "current_runnable": bool(tier_fit.get("current_runnable")),
                    "current_resource_known": bool(tier_fit.get("current_resource_known", True)),
                    "current_gap_gb": float(tier_fit.get("current_gap_gb") or 0.0),
                    "current_hint": str(tier_fit.get("current_hint") or ""),
                    "status": outcome["status"],
                    "status_label": outcome["status_label"],
                    "detail": outcome["detail"],
                }
            )
            if str(tier_cfg.get("id") or "") == "balanced":
                fit = tier_fit
        if not fit:
            tier_cfg = self.tiers_data["tiers"][0]
            fit = evaluate_model(model, hw, tier_cfg, installed=local)
        fingerprint = bench.hardware_fingerprint(hw)
        record = bench.latest_benchmark(self.benchmark_records(), model_id, fingerprint)
        return {
            "model_id": model_id,
            "name": str(model.get("name") or model_id),
            "specs": bench.model_specs(model, record),
            "credibility": bench.credibility_for_model(model, hw, record),
            "breakdown": bench.vram_breakdown(model, hw, installed=local, fit=fit),
            "performance": bench.estimate_performance(model, hw, benchmark=record),
            "fit": fit,
            "tier_results": tier_results,
        }

    def performance_overview(self) -> dict[str, Any]:
        hw = self.hardware()
        installed = self.installed_map()
        records = self.benchmark_records()
        merged = self._merged_catalog()
        models = []
        for model in merged.models():
            local = installed.get(model["id"]) or {}
            models.append(
                {
                    "id": str(model.get("id") or ""),
                    "name": str(model.get("name") or model.get("id") or ""),
                    "category": str(model.get("category") or ""),
                    "vendor": str(model.get("vendor") or ""),
                    "size_gb": float(model.get("size_gb") or 0.0),
                    "runtime": str(model.get("runtime") or ""),
                    "quant": str(model.get("quant") or ""),
                    "installed": bool(local.get("installed")),
                    "source_type": str(model.get("source_type") or "official"),
                }
            )
        candidates: list[dict[str, Any]] = []
        for model in merged.models(category="text"):
            deploy = model.get("deploy") or {}
            raw_ollama = deploy.get("ollama")
            ollama: dict[str, Any] = raw_ollama if isinstance(raw_ollama, dict) else {}
            pull = str(ollama.get("pull") or "").strip()
            if not pull:
                continue
            local = installed.get(model["id"]) or {}
            candidates.append(
                {
                    "model_id": str(model.get("id") or ""),
                    "name": str(model.get("name") or model.get("id") or ""),
                    "ollama_model": pull,
                    "size_gb": float(model.get("size_gb") or 0.0),
                    "quant": str(model.get("quant") or ""),
                    "installed": bool(local.get("installed")),
                    "quality_score": float(model.get("quality_score") or 0.0),
                }
            )
        candidates.sort(key=lambda c: (not c["installed"], -c["quality_score"], c["model_id"]))
        acc = hw.get("accelerator") or {}
        memory = hw.get("memory") or {}
        personalized = hw.get("personalized") or build_personal_recommendation(hw)
        return {
            "generated_at": _now(),
            "personalized": personalized,
            "hardware": {
                "profile": hw.get("profile") or {},
                "accelerator": acc,
                "memory": memory,
                "backends": hw.get("backends") or acc.get("backends") or ["cpu"],
                "multi_gpu": hw.get("multi_gpu") or acc.get("multi_gpu") or {},
                "fingerprint": bench.hardware_fingerprint(hw),
                "personalized": personalized,
            },
            "models": models,
            "benchmark_candidates": candidates,
            "benchmark_records": records,
            "benchmark_count": len(records),
        }

    def run_model_benchmark(self, model_id: str, *, max_tokens: int = 96) -> dict[str, Any]:
        if os.environ.get("LAH_DISABLE_NETWORK") == "1":
            raise RuntimeError("离线模式（LAH_DISABLE_NETWORK=1）已禁用网络请求，无法执行本机 Ollama 跑分")
        model = self._resolve_model(model_id)
        if model is None:
            raise KeyError(f"Unknown model: {model_id}")
        deploy = model.get("deploy") or {}
        raw_ollama = deploy.get("ollama")
        ollama: dict[str, Any] = raw_ollama if isinstance(raw_ollama, dict) else {}
        pull = str(ollama.get("pull") or "").strip()
        if not pull:
            raise ValueError("该模型不是 Ollama 文本模型，暂不支持自动跑分")
        base_url = os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434"
        if not base_url.startswith(("http://", "https://")):
            base_url = "http://" + base_url
        record = bench.run_ollama_benchmark(model_id, pull, base_url=base_url, max_tokens=max_tokens)
        hw = self.hardware()
        record["hardware_fingerprint"] = bench.hardware_fingerprint(hw)
        record["hardware_summary"] = str((hw.get("profile") or {}).get("summary") or "")
        record["model_name"] = str(model.get("name") or model_id)
        record["created_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock:
            records = bench.load_benchmarks(self._benchmarks_path())
            records.append(record)
            # Keep the history bounded (latest 200 measurements).
            bench.save_benchmarks(self._benchmarks_path(), records[-200:])
        return record

    def simulate_upgrade(
        self,
        *,
        vram_gb: float,
        ram_gb: float,
        strategy: str | None = None,
    ) -> dict[str, Any]:
        try:
            vram = float(vram_gb)
            ram = float(ram_gb)
        except (TypeError, ValueError) as exc:
            raise ValueError("显存与内存必须是数字") from exc
        if not (0.0 <= vram <= 256.0):
            raise ValueError("模拟显存需在 0–256 GB 之间")
        if not (1.0 <= ram <= 2048.0):
            raise ValueError("模拟内存需在 1–2048 GB 之间")
        return simulate_hardware_upgrade(
            self.tiers_data,
            self.hardware(),
            self._merged_catalog(),
            self.installed_map(),
            vram_gb=vram,
            ram_gb=ram,
            strategy=strategy,
            launch_context=self._launch_context(),
        )

    # ----------------------------------------------------------------- models
    def _model_fits(self, model: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        # Traverse every tier tag and report the *best* fit (e.g. a model that
        # only fails the hard-tier budget but runs in extreme must not be shown
        # as unusable), plus a per-tier breakdown.
        tags = [t for t in TIER_ORDER if t in (model.get("tier_tags") or [])]
        if not tags:
            tags = ["balanced"]
        local = self.installed_map().get(model["id"]) or {}
        hw = self.hardware()
        fit_by_tier: dict[str, dict[str, Any]] = {}
        for tier_id in tags:
            tier_cfg = next(t for t in self.tiers_data["tiers"] if t["id"] == tier_id)
            tier_fit = evaluate_model(model, hw, tier_cfg, installed=local)
            tier_fit["evaluated_in_tier"] = tier_id
            fit_by_tier[tier_id] = tier_fit
        best_tier = max(
            tags,
            key=lambda tid: (
                FIT_RANK.get(str(fit_by_tier[tid].get("fit") or ""), 0),
                1 if fit_by_tier[tid].get("usable") else 0,
                -TIER_ORDER.index(tid),
            ),
        )
        return copy.deepcopy(fit_by_tier[best_tier]), fit_by_tier

    def _model_fit(self, model: dict[str, Any]) -> dict[str, Any]:
        return self._model_fits(model)[0]

    def _catalog_freshness(self) -> dict[str, Any]:
        try:
            updated = date.fromisoformat(self.catalog.updated_at[:10])
        except ValueError:
            updated = None
        age_days = max(0, (datetime.now(UTC).date() - updated).days) if updated else None
        return {
            "age_days": age_days,
            "stale": bool(age_days is not None and age_days > CATALOG_STALE_AFTER_DAYS),
            "stale_after_days": CATALOG_STALE_AFTER_DAYS,
        }

    def _new_cutoff(self, freshness: dict[str, Any] | None = None) -> str:
        info = freshness or self._catalog_freshness()
        base = _now() if info["stale"] else self.catalog.updated_at
        return _cutoff_month(base, NEW_MODEL_WINDOW_MONTHS)

    def catalog_stats(self) -> dict[str, Any]:
        stats = self.catalog.stats()
        stats.update(self._catalog_freshness())
        return stats

    def _is_new(self, model: dict[str, Any]) -> bool:
        freshness = self._catalog_freshness()
        cutoff = self._new_cutoff(freshness)
        release = str(model.get("release") or "")
        try:
            recent = date.fromisoformat(release + "-01") >= date.fromisoformat(cutoff + "-01")
        except ValueError:
            recent = False
        if recent:
            return True
        if model.get("badge") == "new":
            # badge="new" is only a fallback for malformed/missing release
            # dates; it must never revive models older than the freshness
            # cutoff while the catalog snapshot itself is still fresh.
            try:
                older_than_cutoff = date.fromisoformat(release + "-01") < date.fromisoformat(cutoff + "-01")
            except ValueError:
                older_than_cutoff = False
            if older_than_cutoff:
                return False
            return not freshness["stale"]
        return False

    def model_view(
        self,
        model: dict[str, Any],
        launch_context: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        installed = self.installed_map().get(model["id"]) or {"installed": False, "paths": [], "matched_files": []}
        view = dict(model)
        family = model_family(model)
        installed_families = {
            model_family(self.catalog.get(mid) or {"id": mid})
            for mid, info in self.installed_map().items()
            if info.get("installed")
        }
        view["family"] = family
        view["family_installed"] = family in installed_families
        view["installed"] = bool(installed.get("installed"))
        view["downloadable"] = not is_local_only(model)
        view["local"] = {
            "installed": view["installed"],
            "size_gb": installed.get("local_size_gb"),
            "paths": installed.get("paths") or [],
            "matched_files": installed.get("matched_files") or [],
        }
        view["is_new"] = self._is_new(model)
        fit, fit_by_tier = self._model_fits(model)
        view["fit"] = fit
        view["fit_by_tier"] = copy.deepcopy(fit_by_tier)
        context = launch_context if launch_context is not None else self._launch_context()
        view["launch"] = launch_for_model(model, installed, context=context)
        view["specs"] = bench.model_specs(model)
        return view

    def list_models(
        self,
        category: str | None = None,
        query: str | None = None,
        runtime: str | None = None,
        tier: str | None = None,
        installed_only: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        models = self.catalog.models(category=category, query=query, runtime=runtime, tier=tier)
        if installed_only:
            models = [m for m in models if (self.installed_map().get(m["id"]) or {}).get("installed")]
        total = len(models)
        start = max(0, int(offset or 0))
        page = models[start:] if limit is None else models[start : start + max(0, int(limit))]
        context = self._launch_context()
        views = [self.model_view(m, launch_context=context) for m in page]
        return {
            "catalog_version": self.catalog.version,
            "catalog_updated_at": self.catalog.updated_at,
            "count": len(views),
            "total": total,
            "offset": start,
            "limit": limit,
            "models": views,
        }

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        model = self.catalog.get(model_id)
        return self.model_view(model) if model else None

    # -------------------------------------------------------- recommendations
    def new_model_recommendations(self) -> dict[str, Any]:
        installed = self.installed_map()
        installed_families = {
            model_family(self.catalog.get(mid) or {"id": mid})
            for mid, info in installed.items()
            if info.get("installed")
        }
        freshness = self._catalog_freshness()
        cutoff = self._new_cutoff(freshness)
        items: list[dict[str, Any]] = []
        seen_families: set[str] = set()
        for model in self.catalog.models():
            local = installed.get(model["id"]) or {}
            if local.get("installed"):
                continue
            # Entries with local_match describe a local-only weight bundle; they
            # must not appear as downloadable recommendations on other machines.
            if is_local_only(model):
                continue
            family = model_family(model)
            # If a local-only (or differently named) sibling of the same family
            # is already installed, recommending the download is misleading.
            if family in installed_families or family in seen_families:
                continue
            if not self._is_new(model):
                continue
            fit = self._model_fit(model)
            if not fit["usable"]:
                continue
            seen_families.add(family)
            same_cat_installed = [
                self.catalog.require(mid)
                for mid, info in installed.items()
                if info.get("installed") and (self.catalog.get(mid) or {}).get("category") == model.get("category")
            ]
            upgrade_from = None
            if same_cat_installed:
                older = max(same_cat_installed, key=lambda m: float(m.get("quality_score") or 0))
                if float(older.get("quality_score") or 0) < float(model.get("quality_score") or 0):
                    upgrade_from = {
                        "id": older["id"],
                        "name": older["name"],
                        "quality_score": older.get("quality_score"),
                    }
            release = str(model.get("release") or "")
            try:
                release_is_recent = date.fromisoformat(release + "-01") >= date.fromisoformat(cutoff + "-01")
            except ValueError:
                release_is_recent = False
            if release_is_recent:
                why = f"{cutoff} 以来发布的新模型（近 6 个月）"
            elif model.get("badge") == "new":
                why = f"目录标记为 NEW（发布于 {release}）"
            else:
                why = f"新模型推荐（发布于 {release}）"
            if upgrade_from:
                why += f"；相比已安装的 {upgrade_from['name']} 质量评分更高"
            items.append(
                {
                    "model": self.model_view(model),
                    "why": why,
                    "upgrade_from": upgrade_from,
                }
            )
        items.sort(
            key=lambda i: (
                not i["model"].get("is_new"),
                -float(i["model"].get("quality_score") or 0),
                str(i["model"].get("release") or ""),
            )
        )
        return {
            "catalog_version": self.catalog.version,
            "catalog_updated_at": self.catalog.updated_at,
            "cutoff_month": cutoff,
            "catalog_age_days": freshness["age_days"],
            "catalog_stale": freshness["stale"],
            "catalog_stale_after_days": freshness["stale_after_days"],
            "count": len(items),
            "items": items,
        }

    # ------------------------------------------------------------------- sync
    def _online_config_masked(self) -> tuple[dict[str, Any], str | None]:
        try:
            return resolve_online_config(self.paths).masked(), None
        except OnlineUpdateError as exc:
            # Malformed github/app_update settings must not take down the page:
            # report a config error next to the default online config.
            raw = raw_online_config(self.paths)
            raw["config_error"] = str(exc)
            return raw, str(exc)

    def sync_status(self) -> dict[str, Any]:
        try:
            cfg = resolve_config(self.paths).masked()
        except SupabaseError as exc:
            # Invalid URL in environment/settings must not take down the whole
            # dashboard: report it as a config error instead of sending keys.
            cfg = raw_config(self.paths).masked()
            cfg["configured"] = False
            cfg["config_error"] = str(exc)
        cache = self._load_remote_cache_cached()
        last_sync: dict[str, Any] | None = None
        if cache:
            last_sync = {
                "version": cache.get("version"),
                "fetched_at": cache.get("fetched_at"),
                "source": cache.get("source"),
                "source_type": _snapshot_source_type(cache),
                "updated_at": cache.get("updated_at"),
                "digest": cache.get("digest"),
                "changes": cache.get("changes"),
                "applied_at": cache.get("applied_at"),
            }
        cfg["last_sync"] = last_sync
        online_masked, online_error = self._online_config_masked()
        cfg.update(
            {
                "local_catalog_version": self.catalog.version,
                "local_catalog_updated_at": self.catalog.updated_at,
                "cache_present": cache is not None,
                "catalog_source": self._catalog_source,
                "catalog_source_type": self._catalog_source_type,
                "last_error": self._last_sync_error,
                "online": online_masked,
                "priority": online_masked.get("priority"),
                "fallback": online_masked.get("fallback"),
                "poll_minutes": online_masked.get("poll_minutes"),
                "github": online_masked.get("github"),
                "github_configured": online_masked.get("github_configured", False),
                "online_error": online_error,
                "polling": self.polling_status(),
            }
        )
        return cfg

    def reset_remote_catalog(self) -> dict[str, Any]:
        """Delete the applied remote snapshot and restore the built-in catalog."""

        with self._operation("sync"):
            path = self.paths.remote_catalog_file
            existed = path.exists()
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise RuntimeError(f"无法删除远程目录缓存：{exc}") from exc
            self.catalog.reload()
            with self._lock:
                self._catalog_source = "builtin"
                self._catalog_source_type = "builtin"
                self._last_sync_error = None
                self._invalidate_remote_cache()
                self._invalidate_derived_caches()
            logger.info("remote catalog cache reset (removed=%s); restored builtin v%s", existed, self.catalog.version)
            return {
                "status": "reset",
                "updated": False,
                "cache_removed": existed,
                "message": (
                    "已删除远程目录缓存并恢复内置目录" if existed else "当前没有远程目录缓存，已确认使用内置目录"
                ),
                "local_version": self.catalog.version,
                "local_updated_at": self.catalog.updated_at,
                "catalog_source": "builtin",
                "catalog_source_type": "builtin",
            }

    def update_supabase_config(
        self,
        url: str | None = None,
        anon_key: str | None = None,
        auto_sync: bool | None = None,
        clear_anon_key: bool = False,
        clear_url: bool = False,
    ) -> dict[str, Any]:
        update_config(
            self.paths,
            url=url,
            anon_key=anon_key,
            auto_sync=auto_sync,
            clear_anon_key=clear_anon_key,
            clear_url=clear_url,
        )
        logger.info("Supabase settings updated (auto_sync=%s)", auto_sync)
        self._reconfigure_polling()
        return self.sync_status()

    def update_online_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate + persist online-update settings (priority/GitHub/polling)."""

        updated = _update_online_config(self.paths, patch)
        logger.info(
            "online update settings updated (priority=%s fallback=%s poll_minutes=%s github_enabled=%s)",
            updated.priority,
            updated.fallback,
            updated.poll_minutes,
            updated.github.enabled,
        )
        self._reconfigure_polling()
        return self.sync_status()

    def test_catalog_source(
        self,
        source: str | None = "auto",
        *,
        transport: Any = None,
        client_factory: Any = None,
    ) -> dict[str, Any]:
        """Fetch (without applying) the configured source(s) to test connectivity."""

        requested = str(source or "auto").strip().lower()
        if requested not in {"auto", "supabase", "github"}:
            raise OnlineUpdateError("source 必须是 auto / supabase / github")
        results: list[dict[str, Any]] = []
        if requested in {"auto", "supabase"}:
            results.append(probe_supabase_catalog(self.paths, transport=transport, client_factory=client_factory))
        if requested in {"auto", "github"}:
            results.append(probe_github_catalog(self.paths, transport=transport, client_factory=client_factory))
        ok = any(bool(r.get("ok")) for r in results)
        if requested == "auto":
            if ok:
                status = "ok"
            elif results and all(r.get("status") == "not_configured" for r in results):
                status = "not_configured"
            else:
                status = "error"
            message = "；".join(f"{r.get('label')}：{r.get('message')}" for r in results)
        else:
            status = str(results[0].get("status")) if results else "error"
            message = str(results[0].get("message")) if results else "没有可测试的目录源"
        return {
            "tested_at": _now(),
            "source": requested,
            "status": status,
            "ok": ok,
            "message": message,
            "local_version": self.catalog.version,
            "local_updated_at": self.catalog.updated_at,
            "results": results,
        }

    # --------------------------------------------------------- app update
    def check_app_update(
        self,
        sources: Any = None,
        *,
        transport: Any = None,
        client_factory: Any = None,
    ) -> dict[str, Any]:
        return _check_app_update(self.paths, sources=sources, transport=transport, client_factory=client_factory)

    def app_update_status(self) -> dict[str, Any]:
        return _app_update_status(self.paths)

    def download_app_update(
        self,
        *,
        candidate: dict[str, Any] | None = None,
        output_dir: Path | str | None = None,
        transport: Any = None,
        client_factory: Any = None,
        max_bytes: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "candidate": candidate,
            "output_dir": output_dir,
            "transport": transport,
            "client_factory": client_factory,
        }
        if max_bytes is not None:
            kwargs["max_bytes"] = max_bytes
        if timeout is not None:
            kwargs["timeout"] = timeout
        return _download_app_update(self.paths, **kwargs)

    def install_app_update(
        self,
        *,
        confirm: bool = False,
        allow_unverified: bool = False,
        launch: bool = True,
        exe_path: Path | str | None = None,
        frozen: bool | None = None,
        platform: str | None = None,
        current_exe: str | Path | None = None,
        runner: Any = None,
        download: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _install_app_update(
            self.paths,
            confirm=confirm,
            allow_unverified=allow_unverified,
            launch=launch,
            exe_path=exe_path,
            frozen=frozen,
            platform=platform,
            current_exe=current_exe,
            runner=runner,
            download=download,
        )

    def _record_sync_error(self, message: str | None) -> None:
        with self._lock:
            self._last_sync_error = message

    def sync_catalog(
        self,
        force: bool = False,
        source: str | None = None,
        trigger: str = "manual",
    ) -> dict[str, Any]:
        with self._operation("sync"):
            return self._sync_catalog(force=force, source=source, trigger=trigger)

    def _catalog_source_order(
        self,
        requested: str,
        online_cfg: OnlineConfig,
    ) -> list[str]:
        if requested != "auto":
            return [requested]
        primary = online_cfg.priority
        secondary = "github" if primary == "supabase" else "supabase"
        order = [primary]
        if online_cfg.fallback:
            order.append(secondary)
        return order

    def _attempt_supabase_catalog(
        self,
        cfg: Any,
        cfg_error: str | None,
        *,
        force: bool,
        base: dict[str, Any],
    ) -> dict[str, Any]:
        if cfg_error is not None:
            return {**base, "status": "error", "updated": False, "message": cfg_error}
        if cfg is None or not cfg.configured:
            return {
                **base,
                "status": "not_configured",
                "updated": False,
                "message": "Supabase 未配置：设置 SUPABASE_URL / SUPABASE_ANON_KEY 后即可联网检查模型目录更新",
            }
        try:
            snapshot = SupabaseCatalogClient(cfg).fetch_latest()
            return self._apply_catalog_snapshot(snapshot, force=force, base=base)
        except SupabaseError as exc:
            return {**base, "status": "error", "updated": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - sync must never crash the app
            logger.exception("Supabase catalog sync crashed")
            return {**base, "status": "error", "updated": False, "message": f"同步失败：{exc}"}

    def _attempt_github_catalog(
        self,
        online_cfg: OnlineConfig,
        *,
        force: bool,
        base: dict[str, Any],
    ) -> dict[str, Any]:
        github_cfg = online_cfg.github
        if not github_cfg.enabled:
            return {
                **base,
                "status": "not_configured",
                "updated": False,
                "message": "GitHub 目录源未启用：请在「在线更新」中勾选启用并填写仓库/分支/路径或 raw 直链",
            }
        try:
            snapshot = GitHubCatalogClient(github_cfg).fetch_latest()
            return self._apply_catalog_snapshot(snapshot, force=force, base=base)
        except OnlineUpdateError as exc:
            return {**base, "status": "error", "updated": False, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - sync must never crash the app
            logger.exception("GitHub catalog sync crashed")
            return {**base, "status": "error", "updated": False, "message": f"同步失败：{exc}"}

    def _apply_catalog_snapshot(
        self,
        snapshot: dict[str, Any],
        *,
        force: bool,
        base: dict[str, Any],
    ) -> dict[str, Any]:
        result = apply_snapshot(self.catalog, self.paths, snapshot, force=force)
        if result.get("updated"):
            with self._lock:
                self._catalog_source = "remote"
                self._catalog_source_type = _snapshot_source_type(snapshot)
                self._invalidate_remote_cache()
                self._invalidate_derived_caches()
        # Rebuild base from the post-apply catalog so a successful update
        # reports the new local version instead of the pre-sync value.
        result.update(
            {
                "local_version": self.catalog.version,
                "local_updated_at": self.catalog.updated_at,
                "synced_at": base["synced_at"],
            }
        )
        result["remote_version"] = snapshot["version"]
        result["remote_updated_at"] = snapshot.get("updated_at")
        result["source"] = snapshot.get("source")
        result["source_type"] = _snapshot_source_type(snapshot)
        return result

    def _sync_catalog(self, force: bool = False, source: str | None = None, trigger: str = "manual") -> dict[str, Any]:
        started = time.perf_counter()
        base = {
            "local_version": self.catalog.version,
            "local_updated_at": self.catalog.updated_at,
            "synced_at": _now(),
        }
        requested = str(source or "auto").strip().lower()
        if requested not in {"auto", "supabase", "github"}:
            message = f"不支持的目录源：{source!r}（可选 auto / supabase / github）"
            self._record_sync_error(message)
            return {**base, "status": "error", "updated": False, "message": message}
        try:
            online_cfg = resolve_online_config(self.paths)
        except OnlineUpdateError as exc:
            logger.warning("online settings invalid (%s); using default catalog source order", exc)
            online_cfg = OnlineConfig()
        try:
            supa_cfg = resolve_config(self.paths)
            supa_error: str | None = None
        except SupabaseError as exc:
            supa_cfg = None
            supa_error = str(exc)

        order = self._catalog_source_order(requested, online_cfg)
        attempts: list[dict[str, Any]] = []
        for src in order:
            if src == "supabase":
                outcome = self._attempt_supabase_catalog(supa_cfg, supa_error, force=force, base=base)
            else:
                outcome = self._attempt_github_catalog(online_cfg, force=force, base=base)
            attempts.append({"source": src, "result": outcome})
            status = outcome.get("status")
            if status == "updated":
                break
            if status == "up_to_date":
                break
        rank = {"updated": 6, "up_to_date": 5, "stale": 4, "invalid": 3, "error": 2, "not_configured": 1}
        best = max(attempts, key=lambda item: rank.get(str(item["result"].get("status")), 0))
        final = dict(best["result"])
        final["source_type"] = best["source"]
        final["tried_sources"] = [a["source"] for a in attempts]
        final["fallback_used"] = len(attempts) > 1
        final["attempts"] = [
            {
                "source": a["source"],
                "status": a["result"].get("status"),
                "message": a["result"].get("message"),
                "remote_version": a["result"].get("remote_version"),
                "updated": a["result"].get("updated"),
                "content_changed": a["result"].get("content_changed"),
            }
            for a in attempts
        ]
        if final.get("status") == "not_configured" and len(attempts) > 1:
            final["message"] = "；".join(str(a["result"].get("message")) for a in attempts)
        if final.get("status") in {"error", "invalid"}:
            self._record_sync_error(str(final.get("message") or "catalog sync failed"))
        else:
            self._record_sync_error(None)
        logger.info(
            "catalog sync (%s) finished in %.1f ms: status=%s source=%s tried=%s updated=%s local=v%s remote=v%s",
            trigger,
            (time.perf_counter() - started) * 1000,
            final.get("status"),
            final.get("source_type"),
            ",".join(final["tried_sources"]),
            final.get("updated"),
            self.catalog.version,
            final.get("remote_version"),
        )
        return final

    # -------------------------------------------------------------- dashboard
    def dashboard(self, refresh: bool = False) -> dict[str, Any]:
        hw = self.hardware(refresh=refresh)
        env = self.environment()
        tiers = self.tiers()
        inventory = self.local_inventory(include_items=False)
        recs = self.new_model_recommendations()
        catalog_stats = self.catalog_stats()
        personalized = hw.get("personalized") or build_personal_recommendation(hw)
        return {
            "generated_at": _now(),
            "app": {"name": APP_NAME, "version": APP_VERSION},
            "hardware": hw,
            "personalized": personalized,
            "recommended_tier": personalized.get("legacy_tier"),
            "environment": env,
            "catalog": catalog_stats,
            "tiers": [
                {
                    "id": p["tier"]["id"],
                    "name": p["tier"]["name"],
                    "tagline": p["tier"]["tagline"],
                    "risk": p["tier"]["risk"],
                    "latency": p["tier"]["latency"],
                    "color": p["tier"]["color"],
                    "may_write_disk": bool(p["tier"].get("may_write_disk")),
                    "memory_offload": bool(p["tier"].get("memory_offload")),
                    "covered_categories": p["summary"]["covered_categories"],
                    "category_count": p["summary"]["category_count"],
                    "estimated_download_gb": p["summary"]["estimated_download_gb"],
                    "local_ready_count": p["summary"]["local_ready_count"],
                    "current_runnable_categories": p["summary"].get("current_runnable_categories", 0),
                    "current_needs_release_categories": p["summary"].get("current_needs_release_categories", 0),
                    "roster_count": p["summary"]["roster_count"],
                    "pressure_percent": p["summary"]["pressure_percent"],
                    "pressure_label": p["summary"].get("pressure_label", "档位固有压力"),
                    "pressure_basis": p["summary"].get("pressure_basis", "tier_budget"),
                    "has_disk_streaming": p["summary"]["has_disk_streaming"],
                    "disk_budget": p["summary"].get("disk_budget") or {},
                }
                for p in tiers["tiers"]
            ],
            "local_scan": {
                "scanned_at": inventory.get("scanned_at"),
                "count": inventory.get("count"),
                "total_size_gb": inventory.get("total_size_gb"),
                "installed_count": len(inventory.get("installed_models") or []),
                "matched_model_names": [
                    str(m.get("model_name") or m.get("model_id")) for m in inventory.get("installed_models") or []
                ],
                "never_scanned": bool(inventory.get("never_scanned")),
                "truncated": bool(inventory.get("truncated")),
                "truncated_reason": inventory.get("truncated_reason"),
                "timed_out": bool(inventory.get("timed_out")),
            },
            "planning_basis": tiers["tiers"][0]["summary"].get("planning_basis") if tiers["tiers"] else {},
            "supabase": self.sync_status(),
            "app_update": self.app_update_status(),
            "new_recommendations": recs["items"][:5],
            "catalog_new_count": len(recs["items"]),
        }

    def export_plan(self, redact: bool = True) -> dict[str, Any]:
        plan = {
            "generated_at": _now(),
            "catalog": self.catalog.stats(),
            "hardware": self.hardware(),
            "environment": self.environment(),
            "tiers": self.tiers(),
            "local_inventory": self.local_inventory(include_items=True),
            "new_recommendations": self.new_model_recommendations(),
            "supabase": self.sync_status(),
        }
        return _redact_value(plan) if redact else plan

    def write_plan(self, output: Path | str, redact: bool = True) -> Path:
        out = Path(output).expanduser().resolve()
        atomic_write_json(out, self.export_plan(redact=redact))
        return out
