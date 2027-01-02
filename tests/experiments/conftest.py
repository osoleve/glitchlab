"""Small graphs and bundles shared by the experiment tests."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from glitchlab.engine import GraphEngine
from glitchlab.experiments.bundle import ExperimentBundle
from glitchlab.experiments.inspection import inspect_graph
from glitchlab.experiments.inventory import LocalTransport, WorkerInventory
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import WorkerService
from glitchlab.models import GraphSpec


class GraphBuilder:
    """Write graphs in tests the way a person wires them on the canvas."""

    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.edges: list[dict[str, Any]] = []

    def node(self, name: str, kind: str, title: str | None = None, **config: Any) -> str:
        self.nodes.append({"id": name, "kind": kind, "title": title, "config": config})
        return name

    def wire(self, source: str, target: str) -> None:
        first, out = source.split(".")
        second, into = target.split(".")
        self.edges.append(
            {
                "id": f"e{len(self.edges)}",
                "source": first,
                "source_port": out,
                "target": second,
                "target_port": into,
            }
        )

    def config(self, name: str) -> dict[str, Any]:
        return next(node["config"] for node in self.nodes if node["id"] == name)

    def spec(self) -> GraphSpec:
        return GraphSpec.model_validate({"nodes": self.nodes, "edges": self.edges})


def bass_graph() -> GraphBuilder:
    """Build the lexical ambiguity experiment."""

    graph = GraphBuilder()
    graph.node("target", "text_input", text="Mira played the bass.")
    graph.node("source", "text_input", text="Mira caught the bass.")
    graph.node("model", "checkpoint", model="toy-recurrent-1")
    graph.node("cases", "freeze_cases", "Bass cases")
    graph.node("site", "activation_site", "At bass", match="bass", visits="L2P2")
    graph.node("edit", "edit_activation", "Swap", values="0, 0.5, 1")
    graph.node("instruments", "outcome_group", "Instruments", words="guitar\ndrums\npiano")
    graph.node("fish", "outcome_group", "Fish", words="salmon\ntrout\ntuna")
    graph.node("gap", "compare_outcomes", goal="match_source")
    graph.node("price", "penalty", quantity="unrelated_drift", weight=0.5)
    graph.node("objective", "objective", "Only the meaning")
    graph.node("experiment", "experiment", "Which bass?", question="Does one layer decide?")
    for source, target in [
        ("target.text", "cases.target"),
        ("source.text", "cases.source"),
        ("model.checkpoint", "cases.checkpoint"),
        ("model.checkpoint", "instruments.checkpoint"),
        ("model.checkpoint", "fish.checkpoint"),
        ("cases.cases", "site.cases"),
        ("site.site", "edit.site"),
        ("instruments.outcome", "gap.a"),
        ("fish.outcome", "gap.b"),
        ("gap.criterion", "objective.criteria"),
        ("price.criterion", "objective.criteria"),
        ("cases.cases", "experiment.cases"),
        ("edit.edit", "experiment.edits"),
        ("objective.objective", "experiment.objective"),
    ]:
        graph.wire(source, target)
    return graph


def add_held_out(graph: GraphBuilder, target: str, source: str) -> None:
    """Wire in one held-out pair."""

    graph.node("t2", "text_input", text=target)
    graph.node("s2", "text_input", text=source)
    graph.node("held", "freeze_cases", split="held_out")
    graph.wire("t2.text", "held.target")
    graph.wire("s2.text", "held.source")
    graph.wire("model.checkpoint", "held.checkpoint")
    graph.wire("held.cases", "experiment.cases")


@pytest.fixture
def bass() -> GraphBuilder:
    return bass_graph()


@pytest.fixture
def inventory() -> WorkerInventory:
    return WorkerInventory(
        [
            LocalTransport("first", WorkerService(ToyEngine())),
            LocalTransport(
                "second", WorkerService(ToyEngine(worker_id="second", precision="float32"))
            ),
        ]
    )


@pytest.fixture
def check(tmp_path: Path, inventory: WorkerInventory):
    """Return a function that inspects a graph and gives back every result."""

    def run(graph: GraphBuilder):
        engine = GraphEngine(workspace=tmp_path, worker_inventory=inventory)
        return asyncio.run(inspect_graph(graph.spec(), engine))

    return run


@pytest.fixture
def compile_bundle(check):
    """Return a function that compiles a graph, showing its errors if it cannot."""

    def run(graph: GraphBuilder) -> ExperimentBundle:
        response, compiled = check(graph)
        assert "experiment" in compiled, {k: v.message for k, v in response.nodes.items()}
        result = compiled["experiment"]
        assert result.bundle is not None, result.report.issues
        return result.bundle

    return run


def bank_graph(point: str = "mix_output", **experiment: Any) -> GraphBuilder:
    """Load the two-edit example, reading it exactly as the editor would."""

    path = Path(__file__).resolve().parents[2] / "examples" / "two-edits-one-word.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    graph = GraphBuilder()
    graph.nodes, graph.edges = saved["nodes"], saved["edges"]
    graph.config("read-site")["point"] = point
    graph.config("experiment").update(experiment)
    return graph


@pytest.fixture
def bank() -> GraphBuilder:
    return bank_graph()
