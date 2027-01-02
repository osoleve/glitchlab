"""The terminal commands and the conformance kit they expose."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from glitchlab.experiments.cli import main
from glitchlab.experiments.conformance import check_worker
from glitchlab.experiments.inventory import LocalTransport
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import WorkerService

from .conftest import bass_graph


def test_a_graph_file_can_be_compiled_run_and_read_from_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    graph = tmp_path / "bass.json"
    graph.write_text(json.dumps(bass_graph().spec().model_dump(mode="json")))
    payload, archive = tmp_path / "payload.zip", tmp_path / "run.zip"

    assert main(["compile", str(graph), "-o", str(payload)]) == 0
    assert main(["run", str(payload), "-o", str(archive)]) == 0
    capsys.readouterr()
    assert main(["read", str(archive)]) == 0
    assert "Best settings by mean reward" in capsys.readouterr().out
    assert main(["read", str(archive), "--trials"]) == 0
    printed = capsys.readouterr().out
    assert "[SIMULATED]" in printed
    assert "Edit Layer 2 · pass 2 · after the layer at 1" in printed


async def test_the_conformance_kit_accepts_a_faithful_worker() -> None:
    findings = await check_worker(LocalTransport("faithful", WorkerService(ToyEngine())))

    assert findings
    assert [finding for finding in findings if finding.status == "failed"] == []


async def test_the_conformance_kit_catches_a_worker_that_edits_when_told_not_to() -> None:
    class Leaky(ToyEngine):
        """Nudges one score upward on every pass, whatever it was asked."""

        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            result = super().run(*args, **kwargs)
            self.calls += 1
            drift = 0.01 * self.calls
            scores = {at: [row[0] + drift, *row[1:]] for at, row in result.scores.items()}
            return replace(result, scores=scores)

    findings = await check_worker(LocalTransport("leaky", WorkerService(Leaky())))

    assert any(finding.status == "failed" for finding in findings)
