"""Project-level skill registry loader.

The single source of truth is ``skills/registry.json``. Runtime enable/disable
state is stored in ``data/skill_state.json`` (git-ignored). All document reads
are path-traversal safe and all search invocations run with a timeout and an
argument allow-list derived from the manifest.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import runpy
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from local_ai_hub.lifecycle.config import AppPaths

_ALLOWED_QUERY_RE = re.compile(r"^[\w\s\u4e00-\u9fff\-.,/&()+:'\"#]{1,200}$", re.UNICODE)
SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_SEARCH_LOCK = threading.Lock()


class SkillError(Exception):
    """Base error for skill operations."""


class SkillNotFound(SkillError):
    pass


class SkillDisabled(SkillError):
    pass


class SkillValidationError(SkillError):
    pass


class SkillRegistryService:
    def __init__(self, paths: AppPaths, timeout_seconds: float = 30.0):
        self.paths = paths
        self.skills_dir = paths.skills_dir
        self.registry_file = self.skills_dir / "registry.json"
        # v0.27.0: user-installed skills (Agent mode) live in the data dir and
        # are merged into the registry view without touching the bundled file.
        self.user_skills_dir = (paths.data_dir / "skills").resolve()
        self.user_registry_file = self.user_skills_dir / "registry.json"
        self.state_file = paths.skill_state_file
        self.timeout_seconds = timeout_seconds
        self._lock = threading.RLock()
        self._registry: dict[str, Any] | None = None

    # ------------------------------------------------------------------ load
    def _read_registry(self) -> dict[str, Any]:
        if not self.registry_file.exists():
            raise SkillValidationError(f"Skill registry not found: {self.registry_file}")
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SkillValidationError(f"Skill registry JSON invalid: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
            raise SkillValidationError("Skill registry must contain a 'skills' array")
        ids: set[str] = set()
        for entry in data["skills"]:
            for field in ("id", "name", "version", "path", "enabled"):
                if field not in entry:
                    raise SkillValidationError(f"Skill entry missing field '{field}': {entry.get('id', '?')}")
            if not SKILL_ID_RE.match(str(entry["id"])):
                raise SkillValidationError(f"Invalid skill id: {entry['id']}")
            if entry["id"] in ids:
                raise SkillValidationError(f"Duplicate skill id: {entry['id']}")
            ids.add(entry["id"])
        user_entries: list[dict[str, Any]] = []
        if self.user_registry_file.is_file():
            try:
                user_data = json.loads(self.user_registry_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                user_data = {}
            for entry in (user_data.get("skills") if isinstance(user_data, dict) else None) or []:
                if not isinstance(entry, dict) or not entry.get("id") or not SKILL_ID_RE.match(str(entry["id"])):
                    continue
                if entry["id"] in ids or not entry.get("path"):
                    continue
                if not all(field in entry for field in ("name", "version", "enabled")):
                    continue
                ids.add(str(entry["id"]))
                user_entries.append({**entry, "_base": "user"})
        data = {**data, "skills": [*data.get("skills", []), *user_entries]}
        return data

    def _base_for(self, entry: dict[str, Any]) -> Path:
        return self.user_skills_dir if entry.get("_base") == "user" else self.skills_dir

    def _registry_data(self, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._registry is None or refresh:
                self._registry = self._read_registry()
            return self._registry

    def _read_state(self) -> dict[str, bool]:
        if not self.state_file.exists():
            return {}
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            return {str(k): bool(v) for k, v in data.get("enabled", {}).items()}
        except (OSError, json.JSONDecodeError, AttributeError):
            return {}

    def _write_state(self, state: dict[str, bool]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(
            json.dumps({"enabled": state, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=2),
            encoding="utf-8",
        )

    def _resolve_skill_dir(self, entry: dict[str, Any]) -> Path:
        base = self._base_for(entry)
        skill_dir = (base / str(entry["path"])).resolve()
        root = base.resolve()
        if skill_dir != root and root not in skill_dir.parents:
            raise SkillValidationError(f"Skill path escapes skills directory: {entry['path']}")
        return skill_dir

    def _decorate(self, entry: dict[str, Any], state: dict[str, bool]) -> dict[str, Any]:
        data = dict(entry)
        base = self._base_for(entry)
        skill_dir = self._resolve_skill_dir(entry)
        data["enabled"] = bool(state.get(entry["id"], entry.get("enabled", False)))
        data["manifest_enabled"] = bool(entry.get("enabled", False))
        data["available"] = skill_dir.is_dir()
        data["dir"] = str(skill_dir)
        doc_status = []
        for doc in entry.get("docs", []) or []:
            doc_path = (base / str(doc.get("path", ""))).resolve()
            doc_status.append({**doc, "exists": doc_path.is_file() and (base.resolve() in doc_path.parents)})
        data["docs"] = doc_status
        search_script = (entry.get("entrypoints") or {}).get("search_script")
        data["search_available"] = bool(search_script and (base / search_script).is_file())
        doc_path = (entry.get("entrypoints") or {}).get("skill_doc")
        data["skill_doc_available"] = bool(doc_path and (base / doc_path).is_file())
        return data

    # --------------------------------------------------------------- queries
    def list_skills(self, refresh: bool = False) -> list[dict[str, Any]]:
        registry = self._registry_data(refresh=refresh)
        state = self._read_state()
        skills = [self._decorate(entry, state) for entry in registry["skills"]]
        priority = {"critical": 0, "high": 1, "normal": 2, "low": 3}
        skills.sort(key=lambda s: (priority.get(s.get("priority", "normal"), 2), s.get("id", "")))
        return skills

    def get_skill(self, skill_id: str, refresh: bool = False) -> dict[str, Any]:
        for skill in self.list_skills(refresh=refresh):
            if skill["id"] == skill_id:
                return skill
        raise SkillNotFound(f"Skill not found: {skill_id}")

    def overview(self) -> dict[str, Any]:
        skills = self.list_skills(refresh=True)
        return {
            "registry_file": str(self.registry_file),
            "total": len(skills),
            "enabled": sum(1 for s in skills if s["enabled"]),
            "skills": skills,
        }

    def _require_enabled(self, skill: dict[str, Any]) -> None:
        if not skill["available"]:
            raise SkillValidationError(f"Skill directory missing: {skill['dir']}")
        if not skill["enabled"]:
            raise SkillDisabled(f"Skill is disabled: {skill['id']}")

    # ------------------------------------------------------------------ docs
    def read_doc(self, skill_id: str, doc_id: str) -> dict[str, Any]:
        skill = self.get_skill(skill_id)
        if not skill["available"]:
            raise SkillValidationError(f"Skill directory missing: {skill['dir']}")
        base = self._base_for(skill)
        docs = skill.get("docs") or []
        if doc_id in {"skill", "readme"}:
            entrypoints = skill.get("entrypoints") or {}
            path_rel = entrypoints.get("skill_doc") if doc_id == "skill" else entrypoints.get("upstream_readme")
            if not path_rel:
                raise SkillNotFound(f"Document not registered: {doc_id}")
            title = "SKILL.md" if doc_id == "skill" else "README"
            doc_path = (base / str(path_rel)).resolve()
        else:
            doc = next((d for d in docs if d.get("id") == doc_id), None)
            if not doc:
                raise SkillNotFound(f"Document not registered: {doc_id}")
            path_rel = doc.get("path")
            title = doc.get("title", doc_id)
            doc_path = (base / str(path_rel)).resolve()
        # Traversal guard: must live under the skill base or bundled roots.
        allowed_roots = [
            base.resolve(),
            self.user_skills_dir,
            self.skills_dir.resolve(),
            (self.paths.root / "design-system").resolve(),
            (self.paths.root / "docs").resolve(),
        ]
        if not any(root == doc_path or root in doc_path.parents for root in allowed_roots):
            raise SkillValidationError("Document path escapes allowed directories")
        if not doc_path.is_file():
            raise SkillNotFound(f"Document file missing: {path_rel}")
        content = doc_path.read_text(encoding="utf-8", errors="replace")
        return {
            "skill_id": skill_id,
            "doc_id": doc_id,
            "title": title,
            "path": str(path_rel),
            "size": doc_path.stat().st_size,
            "lines": content.count("\n") + 1,
            "content": content,
        }

    # ------------------------------------------------------------- toggle
    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        self.get_skill(skill_id)
        with self._lock:
            state = self._read_state()
            state[skill_id] = bool(enabled)
            self._write_state(state)
        return self.get_skill(skill_id, refresh=True)

    # --------------------------------------------------------------- search
    def _validate_query(self, query: str) -> str:
        query = (query or "").strip()
        if not query:
            raise SkillValidationError("query must not be empty")
        if len(query) > 200:
            raise SkillValidationError("query is too long (<= 200 chars)")
        if not _ALLOWED_QUERY_RE.match(query):
            raise SkillValidationError("query contains unsupported characters")
        return query

    def search(
        self,
        skill_id: str,
        query: str,
        domain: str | None = None,
        stack: str | None = None,
        max_results: int = 5,
        design_system: bool = False,
    ) -> dict[str, Any]:
        skill = self.get_skill(skill_id)
        self._require_enabled(skill)
        search_meta = skill.get("search") or {}
        script_rel = (skill.get("entrypoints") or {}).get("search_script")
        if not script_rel:
            raise SkillValidationError(f"Skill has no search entrypoint: {skill_id}")
        script = (self.skills_dir / script_rel).resolve()
        if self.skills_dir.resolve() not in script.parents or not script.is_file():
            raise SkillValidationError("Search script is missing or invalid")

        query = self._validate_query(query)
        domain = (domain or "").strip() or None
        stack = (stack or "").strip() or None
        if domain and domain not in (search_meta.get("domains") or []):
            raise SkillValidationError(f"Unsupported domain: {domain}")
        if stack and stack not in (search_meta.get("stacks") or []):
            raise SkillValidationError(f"Unsupported stack: {stack}")
        if not design_system and not domain and not stack:
            raise SkillValidationError("Specify domain, stack or design_system=true")
        try:
            n = max(1, min(int(max_results), 10))
        except (TypeError, ValueError):
            n = 5

        args: list[str] = [query]
        if design_system:
            args.append("--design-system")
        if domain:
            args.extend(["--domain", domain])
        if stack:
            args.extend(["--stack", stack])
        args.extend(["-n", str(n)])

        started = time.perf_counter()
        code, stdout_text, stderr_text = self._run_search_script(script, args)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        output = stdout_text.strip()
        error = stderr_text.strip()
        if code != 0 and not output:
            raise SkillError(f"Skill search failed (exit {code}): {error[:400]}")
        max_chars = 20000
        truncated = len(output) > max_chars
        return {
            "ok": code == 0,
            "skill_id": skill_id,
            "query": query,
            "domain": "design-system" if design_system else domain,
            "stack": stack,
            "design_system": design_system,
            "max_results": n,
            "output": output[:max_chars],
            "truncated": truncated,
            "elapsed_ms": elapsed_ms,
        }

    def _run_search_script(self, script: Path, args: list[str]) -> tuple[int, str, str]:
        """Run the bundled search script in-process.

        Frozen PyInstaller one-file builds cannot spawn ``sys.executable`` as a
        helper without unpacking a second ``_MEI`` temp directory.  That short-
        lived child could fail bootloader cleanup when a newly extracted ``.pyd``
        was still held by antivirus/indexing, popping a scary "Failed to remove
        temporary directory" dialog.  Executing the trusted script in-process
        removes that whole failure mode.
        """

        stdout = io.StringIO()
        stderr = io.StringIO()
        outcome = {"code": 0}

        def _invoke() -> None:
            old_argv = sys.argv
            old_path = list(sys.path)
            sys.argv = [str(script), *args]
            parent = str(script.parent)
            if parent not in sys.path:
                sys.path.insert(0, parent)
            try:
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    runpy.run_path(str(script), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    outcome["code"] = 0
                elif isinstance(code, int):
                    outcome["code"] = code
                else:
                    stderr.write(str(code) + "\n")
                    outcome["code"] = 1
            except Exception:  # noqa: BLE001 - report any skill script failure as tool error
                outcome["code"] = 1
                stderr.write(traceback.format_exc())
            finally:
                sys.argv = old_argv
                sys.path[:] = old_path

        with _SEARCH_LOCK:
            worker = threading.Thread(target=_invoke, name="lah-skill-search", daemon=True)
            worker.start()
            worker.join(self.timeout_seconds)
            if worker.is_alive():
                raise SkillError(f"Skill search timed out after {self.timeout_seconds:g}s")
        return int(outcome["code"]), stdout.getvalue(), stderr.getvalue()

    # --------------------------------------------------------------- verify
    def verify(self, skill_id: str) -> dict[str, Any]:
        skill = self.get_skill(skill_id, refresh=True)
        issues: list[str] = []
        skill_dir = Path(skill["dir"])
        if not skill_dir.is_dir():
            issues.append("skill directory missing")
        entries = skill.get("entrypoints") or {}
        for name, rel in entries.items():
            if name in {"data_dir", "templates_dir"}:
                if not (self.paths.root / "skills" / rel).exists():
                    issues.append(f"entrypoint missing: {name} -> {rel}")
                continue
            base = self._base_for(skill)
            if isinstance(rel, str) and not (base / rel).is_file():
                issues.append(f"entrypoint missing: {name} -> {rel}")
        for doc in skill.get("docs") or []:
            if not doc.get("exists"):
                issues.append(f"doc missing: {doc.get('path')}")
        integrity = skill.get("integrity") or {}
        for rel, prefix in (integrity.get("sha256_prefix") or {}).items():
            file_path = skill_dir / rel
            if not file_path.is_file():
                issues.append(f"integrity file missing: {rel}")
                continue
            actual = hashlib.sha256(file_path.read_bytes()).hexdigest()[: len(prefix)]
            if actual != prefix:
                issues.append(f"checksum mismatch for {rel}: expected {prefix}, got {actual}")
        file_count = sum(1 for p in skill_dir.rglob("*") if p.is_file()) if skill_dir.is_dir() else 0
        return {
            "skill_id": skill_id,
            "ok": not issues,
            "issues": issues,
            "file_count": file_count,
            "expected_file_count": integrity.get("file_count"),
        }
