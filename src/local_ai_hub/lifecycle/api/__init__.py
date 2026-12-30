"""HTTP API layer (FastAPI routers)."""

from local_ai_hub.lifecycle.api.routes_agent_mode import router as agent_mode_router
from local_ai_hub.lifecycle.api.routes_ai_3d import router as ai_3d_router
from local_ai_hub.lifecycle.api.routes_assistant import router as assistant_router
from local_ai_hub.lifecycle.api.routes_coding_tools import router as coding_tools_router
from local_ai_hub.lifecycle.api.routes_cloud import router as cloud_router
from local_ai_hub.lifecycle.api.routes_community import router as community_router
from local_ai_hub.lifecycle.api.routes_core import health_router
from local_ai_hub.lifecycle.api.routes_core import router as core_router
from local_ai_hub.lifecycle.api.routes_deploy import router as deploy_router
from local_ai_hub.lifecycle.api.routes_diagnostics import router as diagnostics_router
from local_ai_hub.lifecycle.api.routes_discovery import router as discovery_router
from local_ai_hub.lifecycle.api.routes_drama import router as drama_router
from local_ai_hub.lifecycle.api.routes_endpoints import router as endpoints_router
from local_ai_hub.lifecycle.api.routes_external_mcp import router as external_mcp_router
from local_ai_hub.lifecycle.api.routes_mcp import router as mcp_router
from local_ai_hub.lifecycle.api.routes_onboarding import router as onboarding_router
from local_ai_hub.lifecycle.api.routes_open_webui import router as open_webui_router
from local_ai_hub.lifecycle.api.routes_storage import router as storage_router
from local_ai_hub.lifecycle.api.routes_trust_snapshot import router as trust_snapshot_router
from local_ai_hub.lifecycle.api.routes_workbench import router as workbench_router
from local_ai_hub.lifecycle.api.routes_works import router as works_router

# Routers shared by the standalone lifecycle app and the default serve app.
# ``health_router`` is only mounted by the standalone app; the default app
# keeps its own ``/api/health`` contract.
LIFECYCLE_ROUTERS = [
    core_router,
    deploy_router,
    discovery_router,
    workbench_router,
    coding_tools_router,
    mcp_router,
    assistant_router,
    agent_mode_router,
    onboarding_router,
    external_mcp_router,
    open_webui_router,
    ai_3d_router,
    diagnostics_router,
    drama_router,
    endpoints_router,
    works_router,
    storage_router,
    community_router,
    trust_snapshot_router,
    cloud_router,
]

ALL_ROUTERS = [health_router, *LIFECYCLE_ROUTERS]

__all__ = ["ALL_ROUTERS", "LIFECYCLE_ROUTERS"]
