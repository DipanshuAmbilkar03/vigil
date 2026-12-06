"""LangGraph assembly.

The graph is deliberately linear with a single retry edge:

    START -> retrieve -> assess -> verify --(invalid)---> assess
                                       \\----(ok)-------> finalize -> END

That is enough to express the repair loop while staying debuggable. A
checkpointer is attached so the compiled graph can be used for durable,
resumable runs and for the human-review interrupt upgrade path.
"""

from __future__ import annotations

import time
from functools import partial
from typing import Any

from vigil.agent.nodes import AgentDeps, AgentState, assess, finalize, make_router, retrieve, verify
from vigil.schemas import IncidentReport, SafetyEvent

try:  # pragma: no cover - exercised only when langgraph is installed
    from langgraph.graph import END, START, StateGraph

    LANGGRAPH_AVAILABLE = True
except Exception:  # pragma: no cover
    LANGGRAPH_AVAILABLE = False


def build_graph(deps: AgentDeps) -> Any:
    if not LANGGRAPH_AVAILABLE:
        raise RuntimeError("langgraph is not installed")

    graph = StateGraph(AgentState)
    graph.add_node("retrieve", partial(retrieve, deps=deps))
    graph.add_node("assess", partial(assess, deps=deps))
    graph.add_node("verify", partial(verify, deps=deps))
    graph.add_node("finalize", partial(finalize, deps=deps))

    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "assess")
    graph.add_edge("assess", "verify")
    graph.add_conditional_edges(
        "verify",
        make_router(deps),
        {"repair": "assess", "finalize": "finalize"},
    )
    graph.add_edge("finalize", END)

    checkpointer = _memory_checkpointer()
    return graph.compile(checkpointer=checkpointer) if checkpointer else graph.compile()


def _memory_checkpointer() -> Any | None:
    try:
        from langgraph.checkpoint.memory import MemorySaver
    except Exception:
        return None
    return MemorySaver()


def run_graph(event: SafetyEvent, deps: AgentDeps, compiled: Any | None = None) -> IncidentReport:
    graph = compiled or build_graph(deps)
    initial: AgentState = {
        "event": event,
        "started_at": time.perf_counter(),
        "trace": [],
        "attempts": 0,
    }
    config = {"configurable": {"thread_id": event.event_id}}
    final_state = graph.invoke(initial, config=config)
    return final_state["report"]
