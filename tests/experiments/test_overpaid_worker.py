"""The overpaid test worker is a separate process, and its lie is caught on the way in."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from glitchlab.experiments.bench import Bench
from glitchlab.experiments.inventory import ProcessTransport, WorkerInventory
from glitchlab.experiments.library import ExperimentLibrary
from glitchlab.experiments.results import load_record, read_results

from .conftest import bank_graph

WORKER = Path(__file__).parents[1] / "workers" / "overpaid.py"


def test_a_whole_worker_process_cannot_talk_its_way_to_first_place(
    compile_bundle, tmp_path: Path
) -> None:
    process = ProcessTransport("overpaid", [sys.executable, str(WORKER)])
    bench = Bench(ExperimentLibrary(tmp_path), WorkerInventory([process]))
    try:
        run_id = bench.start(compile_bundle(bank_graph()), "overpaid")
        bench.wait(run_id, timeout=30)
        results = read_results(load_record(bench.library, run_id))
    finally:
        process.close()
    assert (results.run.status, results.run.disputed) == ("completed", 1)
    (row,) = [row for row in results.rows if row.verdict.status == "disputed"]
    assert row.verdict.claimed_reward - row.verdict.recomputed_reward == pytest.approx(5)
    assert row.index not in results.settings[0].trials
