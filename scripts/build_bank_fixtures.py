"""Rebuild the payloads and worked numbers in docs/experiments/bank from the example graph.

tests/experiments/test_bank.py confirms that the checked-in files still follow from the example.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any

from glitchlab.engine import GraphEngine
from glitchlab.experiments.bench import Bench
from glitchlab.experiments.inspection import inspect_graph
from glitchlab.experiments.inventory import LocalTransport, WorkerInventory
from glitchlab.experiments.library import ExperimentLibrary
from glitchlab.experiments.results import RunRecord, load_record, read_results
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import WorkerService
from glitchlab.models import GraphSpec

ROOT = Path(__file__).resolve().parents[1]
GRAPH = ROOT / "examples" / "two-edits-one-word.json"
FOLDER = ROOT / "docs" / "experiments" / "bank"
POINTS = {"what-it-read": "mix_output", "after-the-layer": "residual_after_layer"}


def interactions(record: RunRecord) -> list[dict[str, Any]]:
    """Work out River minus Money, reward and the interaction for every grid cell."""

    results = read_results(record)
    outcomes = {label: name for name, label in results.experiment.outcomes.items()}
    controls = {item.label: item.id for item in results.experiment.parameters}
    alpha, beta = controls["Change the meaning"], controls["Turn down the later read"]
    cells = {
        (row.settings[alpha].value, row.settings[beta].value): row
        for row in results.rows
        if row.condition == "edit"
    }

    def gap(place: tuple[float, float]) -> float:
        scores = cells[place].outcomes
        return scores[outcomes["River"]] - scores[outcomes["Money"]]

    return [
        {
            "trial": row.index,
            "alpha": a,
            "beta": b,
            "river_minus_money": gap((a, b)),
            "interaction": gap((a, b)) - gap((a, 0)) - gap((0, b)) + gap((0, 0)),
            "corner_trials": [cells[place].index for place in ((a, b), (a, 0), (0, b), (0, 0))],
            "reward": row.reward,
        }
        for (a, b), row in sorted(cells.items())
    ]


def build(folder: Path) -> dict[str, bytes]:
    """Return every generated file by name."""

    transport = LocalTransport("toy-float64", WorkerService(ToyEngine()))
    inventory = WorkerInventory([transport])
    bench = Bench(ExperimentLibrary(folder), inventory)
    files: dict[str, bytes] = {}
    numbers: dict[str, Any] = {}
    for name, point in POINTS.items():
        saved = json.loads(GRAPH.read_text(encoding="utf-8"))
        next(node for node in saved["nodes"] if node["id"] == "read-site")["config"]["point"] = (
            point
        )
        graph = GraphSpec.model_validate(saved)
        engine = GraphEngine(workspace=folder, worker_inventory=inventory)
        _, compiled = asyncio.run(inspect_graph(graph, engine))
        bundle = compiled["experiment"].bundle
        assert bundle is not None, compiled["experiment"].report.issues
        run_id = bench.start(bundle, "toy-float64")
        bench.wait(run_id)
        case = bundle.cases[0]
        files[f"{name}.payload.zip"] = bundle.archive()
        numbers[name] = {
            "point": point,
            "experiment_digest": bundle.digest,
            "target": case.target.model_dump(mode="json"),
            "source": case.source.model_dump(mode="json") if case.source else None,
            "cells": interactions(load_record(bench.library, run_id)),
        }
    files["numbers.json"] = (json.dumps(numbers, ensure_ascii=False, indent=2) + "\n").encode()
    return files


def main() -> int:
    """Write the files."""

    with tempfile.TemporaryDirectory() as folder:
        files = build(Path(folder))
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, payload in files.items():
        (FOLDER / name).write_bytes(payload)
        print(FOLDER / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
