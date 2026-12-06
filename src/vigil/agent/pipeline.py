"""Framework-free execution of the same node graph.

Tests and CI use this; the API uses LangGraph when it is installed. Both paths
call identical node functions, so behaviour cannot drift.
"""

from __future__ import annotations

from typing import Any

from vigil.agent.nodes import AgentDeps, AgentState, assess, finalize, make_router, retrieve, verify
from vigil.schemas import IncidentReport, SafetyEvent


def run_pipeline(event: SafetyEvent, deps: AgentDeps) -> IncidentReport:
    state: AgentState = {
        "event": event,
        "started_at": deps.clock(),
        "trace": [],
        "attempts": 0,
    }

    def apply(update: dict[str, Any]) -> None:
        state.update(update)  # type: ignore[typeddict-item]

    apply(retrieve(state, deps))
    apply(assess(state, deps))
    apply(verify(state, deps))

    route = make_router(deps)
    while route(state) == "repair":
        apply(assess(state, deps))
        apply(verify(state, deps))

    apply(finalize(state, deps))
    return state["report"]
