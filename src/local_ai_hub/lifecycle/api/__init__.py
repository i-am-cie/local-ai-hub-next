"""HTTP API layer (FastAPI routers)."""

from local_ai_hub.lifecycle.api.routes_assistant import router as assistant_router
from local_ai_hub.lifecycle.api.routes_coding_tools import router as coding_tools_router
from local_ai_hub.lifecycle.api.routes_core import router as core_router
from local_ai_hub.lifecycle.api.routes_deploy import router as deploy_router
from local_ai_hub.lifecycle.api.routes_discovery import router as discovery_router
from local_ai_hub.lifecycle.api.routes_mcp import router as mcp_router
from local_ai_hub.lifecycle.api.routes_workbench import router as workbench_router

ALL_ROUTERS = [
    core_router,
    deploy_router,
    discovery_router,
    workbench_router,
    coding_tools_router,
    mcp_router,
    assistant_router,
]

__all__ = ["ALL_ROUTERS"]