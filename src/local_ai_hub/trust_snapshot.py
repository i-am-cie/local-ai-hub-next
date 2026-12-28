"""Signed trust snapshot: verified online data, recipes and trust indexes.

The snapshot is a JSON envelope signed with the existing Ed25519 release key
using domain separation (``lah-trust-snapshot-v1:`` prefix).  Verification is
strict: schema, size, expiry, signature and monotonic version.  Failed
verification never overwrites the local verified cache or safe defaults.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .security import ed25519
from .security.trusted_keys import release_public_keys

SCHEMA = "lah.trust_snapshot"
DOMAIN_PREFIX = b"lah-trust-snapshot-v1:"
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
DEFAULT_TTL_DAYS = 14
DEFAULT_SOURCES = ("https://github.com/i-am-cie/local-ai-hub-next/releases/latest/download/trust-snapshot.json",)
_PACKAGE_SNAPSHOT = Path(__file__).resolve().parent / "data" / "trust_snapshot.json"


class SnapshotError(ValueError):
    """Raised when a trust snapshot fails validation."""


def canonical_envelope(envelope: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(envelope), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def signing_payload(envelope: Mapping[str, Any]) -> bytes:
    return DOMAIN_PREFIX + canonical_envelope(envelope)


def sign_envelope(envelope: Mapping[str, Any], seed: str) -> str:
    return ed25519.sign(signing_payload(envelope), seed).hex()


def verify_envelope(
    envelope: Mapping[str, Any],
    signature_hex: str,
    *,
    public_keys: Sequence[str] | None = None,
) -> bool:
    sig = str(signature_hex or "").strip().lower()
    if len(sig) != 128 or any(ch not in "0123456789abcdef" for ch in sig):
        return False
    if not isinstance(envelope, dict) or envelope.get("schema") != SCHEMA:
        return False
    keys = tuple(public_keys) if public_keys is not None else release_public_keys()
    payload = signing_payload(envelope)
    return any(ed25519.verify(payload, sig, key) for key in keys if key)


def _parse_time(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def validate_envelope(
    envelope: Any,
    *,
    now: datetime | None = None,
    require_fresh: bool = True,
) -> dict[str, Any]:
    if not isinstance(envelope, dict):
        raise SnapshotError("快照不是 JSON 对象")
    encoded = canonical_envelope(envelope)
    if len(encoded) > MAX_SNAPSHOT_BYTES:
        raise SnapshotError("快照超过大小上限")
    if envelope.get("schema") != SCHEMA:
        raise SnapshotError("快照 schema 不匹配")
    version = envelope.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise SnapshotError("快照版本号无效")
    generated = _parse_time(envelope.get("generated_at"))
    expires = _parse_time(envelope.get("expires_at"))
    if generated is None or expires is None or expires <= generated:
        raise SnapshotError("快照时间范围无效")
    current = now or datetime.now(UTC)
    if require_fresh and current >= expires:
        raise SnapshotError("快照已过期")
    if generated > current + timedelta(days=2):
        raise SnapshotError("快照生成时间在未来")
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise SnapshotError("快照缺少 payload")
    for key in ("benchmarks", "recipes", "skill_index", "mcp_index", "blacklist"):
        if key in payload and not isinstance(payload[key], list):
            raise SnapshotError(f"快照 payload.{key} 必须是列表")
    return envelope


def build_recipes(
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Derive compatibility recipes from the bundled catalogs (safe defaults)."""

    base = Path(data_dir) if data_dir else Path(__file__).resolve().parent / "data"
    try:
        tiers = json.loads((base / "tiers.json").read_text(encoding="utf-8")).get("tiers", [])
        models = json.loads((base / "model_catalog.json").read_text(encoding="utf-8")).get("models", [])
    except (OSError, json.JSONDecodeError):
        return []
    recipes: list[dict[str, Any]] = []
    for tier in tiers:
        if not isinstance(tier, dict):
            continue
        tid = str(tier.get("id") or "")
        raw_budgets = tier.get("budgets")
        budgets: dict[str, Any] = raw_budgets if isinstance(raw_budgets, dict) else {}
        vram = float(budgets.get("reference_vram_gb") or 8.0)
        ram = float(budgets.get("reference_ram_gb") or 16.0)
        offload = float(budgets.get("ram_offload_gb") or 0.0)
        for model in models:
            if not isinstance(model, dict) or model.get("category") != "text":
                continue
            min_vram = float(model.get("min_vram_gb") or 0.0)
            min_ram = float(model.get("min_ram_gb") or 0.0)
            if tid != "extreme" and min_vram > vram + 0.01:
                continue
            if min_ram > ram + 0.01 and tid != "extreme":
                continue
            fit = "full_gpu" if min_vram <= vram and offload <= 0 else "partial_offload"
            recipes.append(
                {
                    "tier_id": tid,
                    "model_id": str(model.get("id") or ""),
                    "quant": str(model.get("quant") or "unknown")[:80],
                    "min_vram_gb": min_vram,
                    "min_ram_gb": min_ram,
                    "recommended": {
                        "fit": fit,
                        "num_ctx": 4096 if fit == "full_gpu" else 2048,
                        "ram_offload_gb": round(offload, 1),
                        "vram_reserve_gb": 0.8,
                        "source": "catalog-default",
                    },
                }
            )
    return recipes


def build_default_payload(
    *,
    benchmarks: list[dict[str, Any]] | None = None,
    recipes: list[dict[str, Any]] | None = None,
    skill_index: list[dict[str, Any]] | None = None,
    mcp_index: list[dict[str, Any]] | None = None,
    blacklist: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "benchmarks": list(benchmarks or []),
        "recipes": list(recipes) if recipes is not None else build_recipes(),
        "skill_index": list(skill_index or []),
        "mcp_index": list(mcp_index or []),
        "blacklist": list(blacklist or []),
    }


def make_envelope(
    payload: Mapping[str, Any],
    *,
    version: int,
    ttl_days: int = DEFAULT_TTL_DAYS,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    return {
        "schema": SCHEMA,
        "version": int(version),
        "generated_at": current.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "expires_at": (current + timedelta(days=ttl_days)).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "payload": dict(payload),
    }


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def default_snapshot_urls() -> list[str]:
    raw = os.environ.get("LAH_TRUST_SNAPSHOT_URLS", "").strip()
    if raw:
        return [part.strip() for part in raw.split(",") if part.strip()]
    supabase = os.environ.get("LAH_TRUST_SNAPSHOT_URL", "").strip()
    urls = list(DEFAULT_SOURCES)
    if supabase and supabase not in urls:
        urls.insert(0, supabase)
    return urls


def _default_fetcher(url: str, timeout: float) -> tuple[bytes, bytes]:
    import httpx

    sig_url = url + ".sig" if url.endswith(".json") else url + "/trust-snapshot.json.sig"
    json_url = url if url.endswith(".json") else url + "/trust-snapshot.json"
    headers = {"User-Agent": "LocalAIHub-trust-snapshot/1", "Accept": "application/json, text/plain"}
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(json_url, headers=headers)
        resp.raise_for_status()
        body = resp.content
        if len(body) > MAX_SNAPSHOT_BYTES:
            raise SnapshotError("快照超过大小上限")
        sig_resp = client.get(sig_url, headers=headers)
        sig_resp.raise_for_status()
        sig = sig_resp.content
        if len(sig) > 512:
            raise SnapshotError("签名文件过大")
    return body, sig


class TrustSnapshotClient:
    """Fetch, verify, cache and apply signed trust snapshots."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        urls: Sequence[str] | None = None,
        public_keys: Sequence[str] | None = None,
        builtin_path: Path | str | None = None,
        timeout: float = 4.0,
        fetcher: Callable[[str, float], tuple[bytes, bytes]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.cache_dir = self.data_dir / "trust"
        self.cache_path = self.cache_dir / "trust_snapshot.json"
        self.sig_path = self.cache_dir / "trust_snapshot.json.sig"
        self.state_path = self.cache_dir / "state.json"
        self.urls = list(urls) if urls is not None else default_snapshot_urls()
        self.public_keys = tuple(public_keys) if public_keys is not None else release_public_keys()
        self.builtin_path = Path(builtin_path) if builtin_path else _PACKAGE_SNAPSHOT
        self.timeout = timeout
        self._fetcher = fetcher or _default_fetcher
        self._now = now or (lambda: datetime.now(UTC))

    # ---- state / cache
    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"highest_version": 0, "applied": None}

    def _save_state(self, state: Mapping[str, Any]) -> None:
        _atomic_write(self.state_path, json.dumps(dict(state), ensure_ascii=False, indent=2).encode("utf-8"))

    def _read_verified(self, json_path: Path, sig_path: Path, *, require_fresh: bool) -> dict[str, Any]:
        raw = json_path.read_bytes()
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise SnapshotError("快照超过大小上限")
        envelope = json.loads(raw.decode("utf-8"))
        sig = sig_path.read_text(encoding="utf-8", errors="replace")
        if not verify_envelope(envelope, sig, public_keys=self.public_keys):
            raise SnapshotError("快照签名校验失败")
        return validate_envelope(envelope, now=self._now(), require_fresh=require_fresh)

    def _write_cache(self, body: bytes, sig: str) -> None:
        _atomic_write(self.cache_path, body)
        _atomic_write(self.sig_path, (sig.strip() + "\n").encode("ascii"))

    # ---- public API
    def refresh(self) -> dict[str, Any]:
        state = self._load_state()
        highest = int(state.get("highest_version") or 0)
        errors: list[str] = []
        for url in self.urls:
            try:
                body, sig_raw = self._fetcher(url, self.timeout)
                if len(body) > MAX_SNAPSHOT_BYTES:
                    raise SnapshotError("快照超过大小上限")
                envelope = json.loads(body.decode("utf-8"))
                sig = sig_raw.decode("ascii", errors="ignore")
                if not verify_envelope(envelope, sig, public_keys=self.public_keys):
                    raise SnapshotError("快照签名校验失败")
                validate_envelope(envelope, now=self._now(), require_fresh=True)
                version = int(envelope["version"])
                if version < highest:
                    raise SnapshotError(f"拒绝回滚：快照版本 {version} 低于已应用版本 {highest}")
                self._write_cache(body, sig)
                state = {
                    "highest_version": max(highest, version),
                    "applied": version,
                    "last_verified_at": self._now().isoformat(),
                    "source": "network",
                    "url": url,
                }
                self._save_state(state)
                return self._result("network", envelope, fresh=True, url=url)
            except Exception as exc:  # noqa: BLE001 - try next configured mirror
                errors.append(f"{url}: {str(exc)[:120]}")
        fallback = self.load_offline()
        fallback["errors"] = errors
        if fallback.get("verified"):
            fallback["note"] = "在线快照不可用或未通过校验，已回退到最近一次已验签数据"
        return fallback

    def load_offline(self) -> dict[str, Any]:
        if self.cache_path.is_file() and self.sig_path.is_file():
            try:
                envelope = self._read_verified(self.cache_path, self.sig_path, require_fresh=False)
                state = self._load_state()
                highest = int(state.get("highest_version") or 0)
                if int(envelope["version"]) < highest:
                    raise SnapshotError("缓存版本低于已记录版本")
                fresh = self._is_fresh(envelope)
                return self._result("cache", envelope, fresh=fresh)
            except Exception:  # noqa: BLE001 - fall through to builtin
                pass
        if self.builtin_path.is_file():
            try:
                envelope = self._read_verified(
                    self.builtin_path,
                    self.builtin_path.with_name(self.builtin_path.name + ".sig"),
                    require_fresh=False,
                )
                fresh = self._is_fresh(envelope)
                return self._result("builtin", envelope, fresh=fresh)
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": False,
            "verified": False,
            "fresh": False,
            "source": "none",
            "version": 0,
            "payload": build_default_payload(recipes=[]),
            "note": "没有可用的已验签快照，使用内置安全默认值",
        }

    def _is_fresh(self, envelope: Mapping[str, Any]) -> bool:
        expires = _parse_time(envelope.get("expires_at"))
        return bool(expires and self._now() < expires)

    def _result(self, source: str, envelope: dict[str, Any], *, fresh: bool, url: str = "") -> dict[str, Any]:
        payload = envelope.get("payload") or {}
        return {
            "ok": True,
            "verified": True,
            "fresh": bool(fresh),
            "source": source,
            "url": url,
            "version": int(envelope.get("version") or 0),
            "generated_at": envelope.get("generated_at"),
            "expires_at": envelope.get("expires_at"),
            "payload": payload,
            "note": "",
        }


# ---- merge / lookup helpers
def merge_recipes(
    defaults: list[dict[str, Any]],
    snapshot: Mapping[str, Any] | None,
    *,
    tier_id: str | None = None,
    model_id: str | None = None,
    quant: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Merge verified fresh snapshot recipes with local safe defaults.

    Snapshot recipes only override matching local recipes when the snapshot is
    verified **and** fresh; otherwise defaults are returned untouched.
    """

    result = [dict(r) for r in defaults]
    if not snapshot or not snapshot.get("verified") or not snapshot.get("fresh"):
        return result, "local-default"
    payload = snapshot.get("payload") or {}
    recipes = payload.get("recipes") if isinstance(payload, dict) else None
    if not isinstance(recipes, list):
        return result, "local-default"
    index = {
        (str(r.get("tier_id") or ""), str(r.get("model_id") or ""), str(r.get("quant") or "")): i
        for i, r in enumerate(result)
    }
    for raw in recipes:
        if not isinstance(raw, dict):
            continue
        if tier_id and raw.get("tier_id") != tier_id:
            continue
        if model_id and raw.get("model_id") != model_id:
            continue
        if quant and raw.get("quant") != quant:
            continue
        key = (str(raw.get("tier_id") or ""), str(raw.get("model_id") or ""), str(raw.get("quant") or ""))
        entry = {
            "tier_id": key[0],
            "model_id": key[1],
            "quant": key[2],
            "min_vram_gb": raw.get("min_vram_gb"),
            "min_ram_gb": raw.get("min_ram_gb"),
            "recommended": dict(raw.get("recommended") or {}),
            "source": "trust-snapshot",
            "snapshot_version": snapshot.get("version"),
            "snapshot_updated_at": snapshot.get("generated_at"),
        }
        if key in index:
            result[index[key]] = entry
        else:
            index[key] = len(result)
            result.append(entry)
    return result, f"trust-snapshot-v{snapshot.get('version')}"


def blacklist_match(entry: Mapping[str, Any], blacklist: Sequence[Any]) -> dict[str, Any] | None:
    """Match a candidate against blacklist entries by repo/url/sha256/commit/id."""

    repo = str(entry.get("repo") or "").strip().lower()
    url = str(entry.get("url") or "").strip().lower()
    sha = str(entry.get("sha256") or entry.get("expected_sha256") or "").strip().lower()
    commit = str(entry.get("commit") or entry.get("ref") or "").strip().lower()
    ident = str(entry.get("id") or "").strip().lower()
    name = str(entry.get("name") or "").strip().lower()
    for item in blacklist:
        if not isinstance(item, dict):
            continue
        checks = (
            ("repo", repo, str(item.get("repo") or "").strip().lower()),
            ("url", url, str(item.get("url") or "").strip().lower()),
            ("sha256", sha, str(item.get("sha256") or "").strip().lower()),
            ("commit", commit, str(item.get("commit") or "").strip().lower()),
            ("id", ident, str(item.get("id") or "").strip().lower()),
            ("name", name, str(item.get("name") or "").strip().lower()),
        )
        for field, value, expected in checks:
            if expected and value and expected == value:
                return {"matched": field, "entry": item}
    return None


def index_entry(candidate: Mapping[str, Any], index: Sequence[Any]) -> dict[str, Any] | None:
    """Find a trusted-index entry by id/repo/sha256/commit/url."""

    repo = str(candidate.get("repo") or "").strip().lower()
    url = str(candidate.get("url") or "").strip().lower()
    sha = str(candidate.get("sha256") or candidate.get("expected_sha256") or "").strip().lower()
    commit = str(candidate.get("commit") or candidate.get("ref") or "").strip().lower()
    ident = str(candidate.get("id") or "").strip().lower()
    for item in index:
        if not isinstance(item, dict):
            continue
        if (
            (repo and str(item.get("repo") or "").strip().lower() == repo)
            or (url and str(item.get("url") or "").strip().lower() == url)
            or (sha and str(item.get("sha256") or "").strip().lower() == sha)
            or (commit and str(item.get("commit") or "").strip().lower() == commit)
            or (ident and str(item.get("id") or "").strip().lower() == ident)
        ):
            return item
    return None


def snapshot_age_seconds(result: Mapping[str, Any], now: datetime | None = None) -> float | None:
    expires = _parse_time(result.get("expires_at"))
    if expires is None:
        return None
    current = now or datetime.now(UTC)
    return max(0.0, (expires - current).total_seconds())


def cache_is_atomic_ready(path: Path) -> bool:
    if not path.is_file() or not path.parent.exists():
        return False
    return not any(path.parent.glob(path.name + ".*.tmp"))


__all__ = [
    "DEFAULT_TTL_DAYS",
    "DOMAIN_PREFIX",
    "SCHEMA",
    "SnapshotError",
    "TrustSnapshotClient",
    "blacklist_match",
    "build_default_payload",
    "build_recipes",
    "cache_is_atomic_ready",
    "canonical_envelope",
    "default_snapshot_urls",
    "index_entry",
    "make_envelope",
    "merge_recipes",
    "sign_envelope",
    "signing_payload",
    "snapshot_age_seconds",
    "validate_envelope",
    "verify_envelope",
]
