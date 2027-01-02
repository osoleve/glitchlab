"""The narrow numerical interface a model runtime implements to host experiments.

``TrialRunner`` turns a plan into calls on this interface, and ``WorkerService`` speaks the
wire protocol around it. A hardware runtime can implement these five methods and reuse both,
or implement the documented protocol from scratch.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from .schema import ModelDescriptor, TokenPiece

Vector = list[float]


@dataclass(frozen=True)
class Location:
    """One activation: a point inside one pass through one layer, at one token."""

    layer_index: int
    pass_number: int
    point: str
    position: int


@dataclass(frozen=True)
class StateEdit:
    """One change to the state arriving at a location."""

    operation: Literal["interpolate", "add", "attenuate"]
    strength: float
    vector: Vector | None = None

    def displacement(self, state: Vector) -> Vector:
        """Return how far this edit moves the arriving state."""

        if self.operation == "interpolate":
            assert self.vector is not None
            return [self.strength * (y - x) for x, y in zip(state, self.vector, strict=True)]
        if self.operation == "add":
            assert self.vector is not None
            return [self.strength * value for value in self.vector]
        return [-self.strength * value for value in state]


def apply_edits(state: Vector, edits: Sequence[StateEdit]) -> Vector:
    """Apply simultaneous edits, each measured from the same arriving state.

    Edits of strength zero are skipped before anything else is decided. A lone interpolation at
    full strength then returns the source vector itself, so a patch is exact and not merely
    close after rounding, whatever idle edits share its place.
    """

    edits = [edit for edit in edits if edit.strength != 0]
    if len(edits) == 1 and edits[0].operation == "interpolate" and edits[0].strength == 1:
        assert edits[0].vector is not None
        return list(edits[0].vector)
    result = list(state)
    for edit in edits:
        result = [x + d for x, d in zip(result, edit.displacement(state), strict=True)]
    return result


@dataclass(frozen=True)
class RunResult:
    """What one forward computation returned."""

    scores: dict[int, Vector]
    captures: dict[Location, Vector] = field(default_factory=dict)
    applied: dict[Location, tuple[Vector, Vector]] = field(default_factory=dict)


class ActivationEngine(ABC):
    """A model runtime that can capture, edit and read out."""

    worker_id: str
    label: str
    simulated: bool
    device: str
    isolation: str
    numerics: dict[str, str]
    runtime: dict[str, str]

    @abstractmethod
    def models(self) -> list[ModelDescriptor]:
        """Describe every installed model."""

    @abstractmethod
    def tokenize(self, model: str, text: str) -> list[TokenPiece]:
        """Split text exactly as the model sees it."""

    @abstractmethod
    def token_text(self, model: str, token_id: int) -> str:
        """Return one token's text for display."""

    @abstractmethod
    def run(
        self,
        model: str,
        tokens: Sequence[int],
        *,
        readouts: Sequence[int],
        captures: Sequence[Location] = (),
        edits: dict[Location, list[StateEdit]] | None = None,
    ) -> RunResult:
        """Compute from a clean state, apply edits, and return complete score vectors.

        Each call starts from the original input. Reusing saved prefixes is encouraged, but
        an edit must invalidate everything computed after it.
        """
