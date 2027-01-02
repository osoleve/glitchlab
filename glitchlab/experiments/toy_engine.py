"""The toy network behind the same interface a hardware runtime implements."""

from __future__ import annotations

import platform
import time
from collections import OrderedDict
from collections.abc import Sequence

from .activation_engine import (
    ActivationEngine,
    Location,
    RunResult,
    StateEdit,
    Vector,
    apply_edits,
)
from .schema import ModelDescriptor, TokenPiece
from .toy_model import ToyModel, Trace

SAVED_PREFIXES = 64


class ToyEngine(ActivationEngine):
    """Run the toy network in this process, resuming from saved states."""

    simulated = True
    isolation = "No isolation. The toy network has no tools, network access or weights."

    def __init__(
        self,
        *,
        worker_id: str = "toy-float64",
        label: str = "Toy bench",
        precision: str = "float64",
        latency_ms: float = 0,
    ) -> None:
        self.worker_id = worker_id
        self.label = label
        self.device = "CPU (simulated accelerator)"
        self.numerics = {"activations": precision, "scores": precision, "path": "deterministic"}
        self.runtime = {"python": platform.python_version(), "engine": "toy-engine/1"}
        self.latency_ms = latency_ms
        self.network = ToyModel(precision=precision)
        self._saved: OrderedDict[tuple[int, ...], Trace] = OrderedDict()

    def models(self) -> list[ModelDescriptor]:
        """Describe the one toy model."""

        descriptor = self.network.describe()
        precision = self.numerics["activations"]
        return [
            descriptor.model_copy(update={"activation_dtype": precision, "score_dtype": precision})
        ]

    def tokenize(self, model: str, text: str) -> list[TokenPiece]:
        """Split text into words and bytes."""

        return self.network.tokenize(text)

    def token_text(self, model: str, token_id: int) -> str:
        """Return one token's text."""

        return self.network.token_text(token_id)

    def _clean(self, tokens: tuple[int, ...]) -> Trace:
        trace = self._saved.get(tokens)
        if trace is None:
            trace = self.network.forward(tokens)
            self._saved[tokens] = trace
            if len(self._saved) > SAVED_PREFIXES:
                self._saved.popitem(last=False)
        else:
            self._saved.move_to_end(tokens)
        return trace

    def run(
        self,
        model: str,
        tokens: Sequence[int],
        *,
        readouts: Sequence[int],
        captures: Sequence[Location] = (),
        edits: dict[Location, list[StateEdit]] | None = None,
    ) -> RunResult:
        """Restore the untouched state and recompute everything after the first edit."""

        if self.latency_ms:
            time.sleep(self.latency_ms / 1000)
        applied: dict[Location, tuple[Vector, Vector]] = {}

        def key(location: Location) -> tuple[int, str, int]:
            visit = self.network.visit_index[(location.layer_index, location.pass_number)]
            return visit, location.point, location.position

        def hook(location: Location, changes: list[StateEdit]):
            def change(state: Vector) -> Vector:
                result = apply_edits(state, changes)
                applied[location] = (state, self.network._stored(result))
                return result

            return change

        trace = self.network.forward(
            tuple(tokens),
            {key(location): hook(location, changes) for location, changes in (edits or {}).items()},
            self._clean(tuple(tokens)),
        )
        return RunResult(
            scores={position: self.network.scores(trace, position) for position in readouts},
            captures={location: trace.at(key(location)) for location in captures},
            applied=applied,
        )
