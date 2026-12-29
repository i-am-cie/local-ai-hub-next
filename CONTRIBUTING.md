# Contributing

Thanks for improving Local AI Hub! Please keep changes small, offline-safe, and
focused.

## Development setup

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

`requirements-dev.txt` 通过 `-e .[dev]` 引用 `pyproject.toml`，依赖以 `pyproject.toml` 为单一来源。

## Required checks before opening a PR

```bash
ruff check .
ruff format --check .
mypy
pytest -q --cov=local_ai_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
```

- Keep tests deterministic and offline. Monkeypatch `detect_hardware` /
  `detect_environment` in API tests; use `httpx.MockTransport` for Supabase and
  `tmp_path` for all runtime data.
- Do not commit model weights, caches, `.env` files, API keys, or real user
  paths (use `{MODEL_ROOT}` / `{MODEL_DIR}` / `{TOOLS_ROOT}` / `{LLAMA_CPP_DIR}`
  placeholders and `~/.local-ai-hub/local_overrides.json`).
- Catalog data changes (`src/local_ai_hub/data/model_catalog.json`) **must**
  increment `version` and add a `changelog` entry; CI runs
  `scripts/check_catalog_bump.py` to enforce this.
- ComfyUI workflow identifiers must be snake_case and no empty-node workflow
  JSON files are shipped (v7+; commands tell users to supply their own graph). Current catalog is v11 (with `family` dedupe metadata).
  `release` fields use `YYYY-MM`.
- Keep user-facing copy in Chinese and preserve dark-theme contrast.

## Commit / PR style

Use focused commits (`fix:`, `feat:`, `docs:`, `test:`, `chore:`). Fill in the
PR template and mention any security-boundary or catalog-version change.

## Security and community

- Report vulnerabilities privately via [SECURITY.md](SECURITY.md); do not post
  secrets, tokens, or personal paths in public issues or pull requests.
- Participation is governed by our [Code of Conduct](CODE_OF_CONDUCT.md).
- See [docs/README.md](docs/README.md) for the documentation map, including
  which architecture documents reflect the current desktop codebase.

## License

本项目自 v0.27.1 起以 GNU AGPL v3.0（AGPL-3.0-only）授权；提交贡献即表示你同意按该许可证分发。更早版本保持其原许可证。
