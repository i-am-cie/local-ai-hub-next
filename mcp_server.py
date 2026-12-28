#!/usr/bin/env python
"""Compatibility launcher for the MCP stdio server.

Prefer ``python -m local_ai_hub.desktop_app --mcp-stdio`` (or
``LocalAIHub.exe --mcp-stdio``); this wrapper remains available for MCP client
configurations that point at a script path.
"""

from __future__ import annotations

from local_ai_hub.desktop_app import _run_mcp_stdio


def main() -> int:
    return _run_mcp_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
