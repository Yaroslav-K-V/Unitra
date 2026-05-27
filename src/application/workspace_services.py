"""Barrel module — public API for application/workspace_*.

The original monolithic file (~1800 lines, 4 classes) was split into:
  - _workspace_common.py    : module constants, helpers, FailureFixTransformer
  - workspace_service.py    : WorkspaceService
  - agent_orchestrator.py   : AgentOrchestrator
  - workspace_job_service.py: WorkspaceJobService

This module re-exports the public names so existing imports keep working:
    from src.application.workspace_services import WorkspaceService, ...
"""

# subprocess is re-exported for back-compat with tests that do
# `monkeypatch.setattr(workspace_services.subprocess, "run", ...)` — keeps the
# split transparent for existing patch sites.
import subprocess  # noqa: F401 — re-exported

from src.application._workspace_common import (
    AI_REPAIR_ACTIONS,
    AI_REPAIR_ELIGIBLE_CATEGORIES,
    FailureFixTransformer,
    build_source_binding_preamble,
)
from src.application.agent_orchestrator import AgentOrchestrator
from src.application.workspace_job_service import WorkspaceJobService
from src.application.workspace_service import WorkspaceService

__all__ = [
    "AI_REPAIR_ACTIONS",
    "AI_REPAIR_ELIGIBLE_CATEGORIES",
    "AgentOrchestrator",
    "FailureFixTransformer",
    "WorkspaceJobService",
    "WorkspaceService",
    "build_source_binding_preamble",
]
