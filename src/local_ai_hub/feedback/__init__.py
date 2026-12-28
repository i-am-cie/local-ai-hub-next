"""Feedback center (v0.22.0): optional login, feedback storage and value triage.

Public surface:

* :class:`FeedbackService` – offline-first facade used by desktop / API / CLI.
* :class:`FeedbackStore` – SQLite storage for tickets, events, accounts and tokens.
* :mod:`local_ai_hub.feedback.triage` / :mod:`report` – rule filter, dedupe and
  value scoring (heuristic + optional OpenAI-compatible LLM).
* :mod:`local_ai_hub.feedback.oauth` / :mod:`server` – self-hosted backend with
  optional QQ / WeChat OAuth binding.
"""

from __future__ import annotations

from .models import (
    FEEDBACK_TYPES,
    PRIORITIES,
    PRIORITY_LABELS,
    STATUSES,
    FeedbackError,
    FeedbackValidationError,
    normalize_status,
    normalize_submission,
    status_label,
    type_label,
)
from .service import DEFAULT_FEEDBACK_CONFIG, FeedbackService, mask_secret
from .store import FeedbackStore

__all__ = [
    "DEFAULT_FEEDBACK_CONFIG",
    "FEEDBACK_TYPES",
    "PRIORITIES",
    "PRIORITY_LABELS",
    "STATUSES",
    "FeedbackError",
    "FeedbackService",
    "FeedbackStore",
    "FeedbackValidationError",
    "mask_secret",
    "normalize_status",
    "normalize_submission",
    "status_label",
    "type_label",
]
