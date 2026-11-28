"""Solution Architecture pipeline — Business Objective → ArchitectureRequirements."""

from __future__ import annotations

from typing import Any

_LAZY_EXPORTS = {
    "ArchitectureJob",
    "ArchitecturePipelineOrchestrator",
    "PipelineConfiguration",
    "PipelineDAG",
    "PipelineDAGError",
    "PipelineExecutionError",
    "PipelineExecutionLog",
    "PipelineNode",
    "PipelineResult",
    "PipelineStatus",
    "StageNode",
    "build_default_pipeline_dag",
}

__all__ = sorted(_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        from app.architecture import pipeline_orchestrator

        return getattr(pipeline_orchestrator, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | _LAZY_EXPORTS)
