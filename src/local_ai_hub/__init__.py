"""Local AI Hub — 本地 AI 模型配置与目录管理核心包."""

from .config import APP_NAME, APP_VERSION
from .service import HubService

__all__ = ["APP_NAME", "APP_VERSION", "HubService"]
__version__ = APP_VERSION
