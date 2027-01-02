"""Evaluate a graph while it is being drawn, without running anything expensive.

Each node gets a status and a small view for the canvas. A node that cannot be worked out
yet does not stop the others, so half-finished graphs still give useful feedback.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..engine import GraphEngine
from ..models import GraphEdge, GraphNode, GraphRunFailure, GraphSpec
from ..workflows import FOLD_KIND_PREFIX, WORKFLOW_KIND_PREFIX
from .authoring import EXPERIMENT_KINDS
from .compiler import CompileIssue, CompileResult, ExperimentReport
from .inventory import WorkerError
from .schema import ModelDescriptor

#: Nodes that call a service, download data or write files. Checking never triggers them.
DEFERRED_KINDS = {"completion", "huggingface_dataset", "write_file"}
PREVIEW_CASES = 12


class NodeInspection(BaseModel):
    """What is known about one node right now."""

    status: Literal["ready", "incomplete", "waiting", "needs_run", "error"]
    message: str = ""
    issues: list[CompileIssue] = Field(default_factory=list)
    view: dict[str, Any] = Field(default_factory=dict)


class InspectionResponse(BaseModel):
    """Live feedback for every experiment node and whatever feeds it."""

    nodes: dict[str, NodeInspection]
    experiments: dict[str, ExperimentReport]


def _relevant(graph: GraphSpec) -> set[str]:
    """Keep experiment nodes and everything upstream of them."""

    incoming: dict[str, list[str]] = defaultdict(list)
    for edge in graph.edges:
        incoming[edge.target].append(edge.source)
    found: set[str] = set()
    pending = [node.id for node in graph.nodes if node.kind in EXPERIMENT_KINDS]
    while pending:
        node_id = pending.pop()
        if node_id not in found:
            found.add(node_id)
            pending.extend(incoming[node_id])
    return found


def _deferred(engine: GraphEngine, node: GraphNode, depth: int = 0) -> bool:
    """Say whether running a node, or a workflow inside it, would do deferred work."""

    if node.kind in DEFERRED_KINDS:
        return True
    if not node.kind.startswith((WORKFLOW_KIND_PREFIX, FOLD_KIND_PREFIX)) or depth > 32:
        return depth > 32
    workflow = engine.workflow_store.get_by_kind(node.kind, node.config)
    return any(_deferred(engine, child, depth + 1) for child in workflow.graph.nodes)


def _model_view(descriptor: ModelDescriptor) -> dict[str, Any]:
    return {
        "ref": descriptor.ref,
        "label": descriptor.label,
        "description": descriptor.description,
        "simulated": descriptor.simulated,
        "checkpoint_digest": descriptor.checkpoint_digest,
        "width": descriptor.width,
        "layers": descriptor.layers,
        "passes": descriptor.passes,
        "repeated_layers": descriptor.repeated_layers,
        "vocabulary_size": descriptor.vocabulary_size,
        "points": [point.model_dump() for point in descriptor.points],
        "sites": [site.model_dump() for site in descriptor.sites],
        "notes": descriptor.notes,
    }


def _case_view(cases: dict[str, Any], resolved: list[dict[str, Any]] | None) -> dict[str, Any]:
    def side(frozen: dict[str, Any] | None, found: dict[str, Any] | None) -> Any:
        if frozen is None:
            return None
        return {
            "text": frozen["text"],
            "tokens": [{"id": piece["id"], "text": piece["text"]} for piece in frozen["tokens"]],
            "index": found["index"] if found else None,
        }

    return {
        "count": len(cases["cases"]),
        "split": cases["split"],
        "family": cases["family"],
        "cases": [
            {
                name: side(case[name], resolved[index][name] if resolved else None)
                for name in ("target", "source")
            }
            for index, case in enumerate(cases["cases"][:PREVIEW_CASES])
        ],
    }


def _outcome_view(outcome: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": outcome["origin"]["title"],
        "words": [
            {"text": member["text"], "pieces": [piece["text"] for piece in member["tokens"]]}
            for member in outcome["members"]
        ],
    }


def _view(
    engine: GraphEngine, node: GraphNode, inputs: dict[str, Any], output: dict[str, Any]
) -> dict[str, Any]:
    """Describe a node for the canvas, using its inputs even when it has an error."""

    value = next(iter(output.values()), None)
    inventory = engine.worker_inventory
    if node.kind == "checkpoint" and value:
        return {"model": _model_view(inventory.model(value["model"]))}
    if node.kind == "freeze_cases" and value:
        return _case_view(value, None)
    if node.kind == "activation_site" and inputs.get("cases"):
        cases = inputs["cases"]
        view = _case_view(cases, value["resolved"] if value else None)
        view["model"] = _model_view(inventory.model(cases["model"]))
        view["visits"] = value["visits"] if value else []
        return view
    if node.kind == "edit_activation" and inputs.get("site"):
        site = inputs["site"]
        return {
            "values": value["values"] if value else [],
            "visits": site["visits"],
            "direction": (
                inputs["direction"]["origin"]["title"] if inputs.get("direction") else None
            ),
        }
    if node.kind == "outcome_group" and value:
        return _outcome_view(value)
    if node.kind == "compare_outcomes":
        return {
            side: _outcome_view(inputs[side]) if inputs.get(side) else None for side in ("a", "b")
        }
    if node.kind == "objective" and value:
        return {
            "relations": [
                {
                    "a": relation["a"]["origin"]["title"],
                    "b": relation["b"]["origin"]["title"],
                    "goal": relation["goal"],
                    "amount": relation["amount"],
                    "weight": relation["weight"],
                    "term_weight": term["weight"],
                }
                for term in value["distances"]
                for relation in term["relations"]
            ],
            "penalties": [
                {"quantity": item["quantity"], "weight": item["weight"]}
                for item in value["penalties"]
            ],
        }
    return {}


async def inspect_graph(
    graph: GraphSpec, engine: GraphEngine
) -> tuple[InspectionResponse, dict[str, CompileResult]]:
    """Work out as much of a graph as possible and compile every experiment that is complete."""

    relevant = _relevant(graph)
    nodes = {node.id: node for node in graph.nodes if node.id in relevant}
    incoming: dict[str, list[GraphEdge]] = defaultdict(list)
    for edge in graph.edges:
        if edge.target in nodes and edge.source in nodes:
            incoming[edge.target].append(edge)
    found: dict[str, NodeInspection] = {}
    outputs: dict[str, dict[str, Any]] = {}
    compiled: dict[str, CompileResult] = {}

    async def examine(node: GraphNode) -> NodeInspection:
        try:
            definition = engine._node_definition(node)
        except ValueError as exc:
            return NodeInspection(status="error", message=str(exc))
        ports = {port["name"]: port for port in definition["inputs"]}
        wired = {edge.target_port for edge in incoming[node.id]}
        stray = wired - set(ports)
        if stray:
            return NodeInspection(
                status="error", message=f"There is no input named {sorted(stray)[0]!r}."
            )
        ready = [edge for edge in incoming[node.id] if edge.source in outputs]
        try:
            # Partial inputs still give the canvas something to draw.
            partial = engine._gather_inputs(node, {node.id: ready}, outputs)
            effective, native = engine._apply_control_inputs(node, partial)
        except (KeyError, ValueError) as exc:
            return NodeInspection(status="error", message=str(exc))
        missing = [
            port["label"] for name, port in ports.items() if port["required"] and name not in wired
        ]
        if missing:
            return NodeInspection(
                status="incomplete",
                message=f"Connect {' and '.join(missing)}.",
                view=_view(engine, effective, native, {}),
            )
        if len(ready) != len(incoming[node.id]):
            blocked = {edge.source for edge in incoming[node.id]} - set(outputs)
            waiting_for_run = any(
                found[item].status == "needs_run"
                or (found[item].status == "waiting" and "run" in found[item].message.lower())
                for item in blocked
                if item in found
            )
            return NodeInspection(
                status="waiting",
                message=(
                    "Needs a value that only exists after a run."
                    if waiting_for_run
                    else "Waiting for a node before this one."
                ),
                view=_view(engine, effective, native, {}),
            )
        try:
            if _deferred(engine, node):
                return NodeInspection(status="needs_run", message="Run the graph to fill this in.")
            value = await engine._execute_node(effective, native)
            value = engine._append_control_outputs(effective, value)
            outputs[node.id] = value
            result = NodeInspection(status="ready", view=_view(engine, effective, native, value))
        except (GraphRunFailure, WorkerError, OSError, KeyError, TypeError, ValueError) as exc:
            # A card nobody has wired yet is unfinished, not wrong.
            untouched = bool(ports) and not incoming[node.id]
            result = NodeInspection(
                status="incomplete" if untouched else "error",
                message=str(exc),
                view=_view(engine, effective, native, {}),
            )
        outcome = engine.compiled.get((node.id,))
        if outcome is not None:
            compiled[node.id] = outcome
            result.issues = outcome.report.issues
        return result

    pending = dict(nodes)
    while pending:
        batch = [
            node
            for node in pending.values()
            if all(edge.source in found for edge in incoming[node.id])
        ]
        if not batch:
            for node_id in pending:
                found[node_id] = NodeInspection(
                    status="error", message="This node is part of a loop."
                )
            break
        for node in batch:
            found[node.id] = await examine(node)
            del pending[node.id]

    # A compile problem usually belongs to a node upstream of the Experiment, so show it there.
    for result in compiled.values():
        for issue in result.report.issues:
            owner = found.get(issue.node_id or "")
            if owner is None or issue in owner.issues:
                continue
            owner.issues.append(issue)
    return (
        InspectionResponse(
            nodes=found,
            experiments={node_id: result.report for node_id, result in compiled.items()},
        ),
        compiled,
    )
