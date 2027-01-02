"""A small recurrent network whose every number can be checked by hand.

It exists so the whole experiment lifecycle can run without weights or a GPU. The forward
pass uses only addition, subtraction, multiplication, division and square roots, which
IEEE 754 rounds identically everywhere, so its activations and scores repeat bit for bit.
All constants and words live in ``toy_model.json``.

For visit ``v`` (one pass through one layer), position ``p`` and axis ``i``:

    mix      a[p][i] = Σ_{q≤p} h[q][i] / (1 + decay·(p−q))  ÷  Σ_{q≤p} 1 / (1 + decay·(p−q))
    agree    g[i]    = h[i]·a[i]                                  (concept axes only)
    push     r[i]    = gain·(g[i] − competition·h[i]·Σ_{j≠i} g[j]) + copy·a[i] + Σ_j X[i][j]·a[j]
    update   h'[i]   = h[i] + step · r[i] / (1 + |r[i]|)

    X[i][j] = (((7i + 11j + 3) mod 13) − 6) / crosstalk_divisor

Scores are ``score_scale · Σ_i U[token][i]·h[i] / rms(h) + bias[token]``.
"""

from __future__ import annotations

import json
import math
import struct
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from sys import byteorder
from typing import Any

from .canonical import digest_of, sha256_hex
from .schema import ActivationPoint, ModelDescriptor, SiteSupport, TokenPiece

Vector = list[float]
#: visit index, point name, position
Location = tuple[int, str, int]
Edit = Callable[[Vector], Vector]

MIX_OUTPUT = "mix_output"
AFTER_LAYER = "residual_after_layer"
BYTE_TOKENS = 256


def vector_bytes(values: Vector) -> bytes:
    """Encode an array as little-endian float64."""

    packed = array("d", values)
    if byteorder == "big":
        packed.byteswap()
    return packed.tobytes()


def vector_digest(values: Vector) -> str:
    """Hash an array's exact contents."""

    return sha256_hex(vector_bytes(values))


@dataclass(frozen=True)
class Trace:
    """Activations at every visit and position, plus the final state."""

    tokens: tuple[int, ...]
    mixes: list[list[Vector]]
    residuals: list[list[Vector]]

    def at(self, location: Location) -> Vector:
        """Read one captured activation."""

        visit, point, position = location
        return (self.mixes if point == MIX_OUTPUT else self.residuals)[visit][position]


class ToyModel:
    """The network, its tokenizer and its description."""

    def __init__(self, *, precision: str = "float64") -> None:
        if precision not in {"float64", "float32"}:
            raise ValueError(f"Unknown precision {precision!r}.")
        path = Path(__file__).with_name("toy_model.json")
        self.card: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        self.precision = precision
        self.axes: list[str] = self.card["axes"]
        self.width = len(self.axes)
        self.concepts: int = self.card["concept_axes"]
        self.layers: list[dict[str, float]] = self.card["layers"]
        self.repeated: list[int] = self.card["repeated_layers"]
        self.passes: int = self.card["repeats"]
        divisor = self.card["crosstalk_divisor"]
        self.crosstalk = [
            [(((7 * i + 11 * j + 3) % 13) - 6) / divisor for j in range(self.width)]
            for i in range(self.width)
        ]
        first, last = self.repeated[0], self.repeated[-1]
        self.visits: list[tuple[int, int]] = [
            *((layer, 1) for layer in range(first)),
            *((layer, turn) for turn in range(1, self.passes + 1) for layer in self.repeated),
            *((layer, 1) for layer in range(last + 1, len(self.layers))),
        ]
        self.visit_index = {visit: index for index, visit in enumerate(self.visits)}
        words = self.card["words"]
        self.word_ids = {word["text"]: BYTE_TOKENS + index for index, word in enumerate(words)}
        self.longest_word = max(len(word) for word in self.word_ids)
        load = self.card["byte_load"]
        self.embeddings = [self._carry(byte % 4, load) for byte in range(BYTE_TOKENS)]
        self.output = [self._carry(byte // 4 % 4, load) for byte in range(BYTE_TOKENS)]
        self.bias: list[float] = [self.card["byte_bias"]] * BYTE_TOKENS
        for word in words:
            self.embeddings.append(self._vector(word["embed"]))
            self.output.append(self._vector(word["unembed"]))
            self.bias.append(word["bias"])
        self.vocabulary_size = len(self.bias)
        self._output_columns = [
            [(axis, load) for axis, load in enumerate(row) if load] for row in self.output
        ]

    def _carry(self, slot: int, load: float) -> Vector:
        values = [0.0] * self.width
        values[self.concepts + slot] = load
        return values

    def _vector(self, loads: dict[str, float]) -> Vector:
        values = [0.0] * self.width
        for axis, load in loads.items():
            values[self.axes.index(axis)] = load
        return values

    @cached_property
    def checkpoint_digest(self) -> str:
        """Identify the constants and words, whatever precision runs them."""

        return digest_of(self.card)

    @cached_property
    def tokenizer_digest(self) -> str:
        """Identify the text-to-token mapping alone."""

        return digest_of({"bytes": BYTE_TOKENS, "words": list(self.word_ids)})

    def describe(self) -> ModelDescriptor:
        """Return the capabilities a compiler needs to validate against."""

        return ModelDescriptor(
            ref=self.card["name"],
            label="Toy recurrent network",
            description=self.card["description"],
            simulated=True,
            checkpoint_digest=self.checkpoint_digest,
            tokenizer_digest=self.tokenizer_digest,
            width=self.width,
            layers=len(self.layers),
            passes=self.passes,
            repeated_layers=self.repeated,
            vocabulary_size=self.vocabulary_size,
            max_tokens=self.card["max_tokens"],
            activation_dtype="float64",
            score_dtype="float64",
            points=[
                ActivationPoint(
                    id=AFTER_LAYER,
                    label="After the layer",
                    description="The running state once this layer has updated it.",
                ),
                ActivationPoint(
                    id=MIX_OUTPUT,
                    label="What it read",
                    description="The blend of earlier positions this layer is about to use.",
                ),
            ],
            sites=[
                SiteSupport(
                    layer_index=layer,
                    passes=list(range(1, self.passes + 1)) if layer in self.repeated else [1],
                    points=[AFTER_LAYER, MIX_OUTPUT],
                )
                for layer in range(len(self.layers))
            ],
            notes=[
                f"Axes: {', '.join(self.axes)}.",
                f"Known words: {', '.join(sorted({word.strip() for word in self.word_ids}))}.",
                *self._spelling_note(),
                "Any other text is split into single bytes that carry almost no meaning.",
                "Word meanings were written by hand, so results say nothing about a real model.",
            ],
        )

    def _spelling_note(self) -> list[str]:
        """Say which words are two tokens, one with a leading space and one without."""

        both = [word for word in self.word_ids if f" {word}" in self.word_ids]
        if not both:
            return []
        return [
            "A word with a space before it is its own token. These also have a second token "
            f"without the space: {', '.join(sorted(both))}."
        ]

    def tokenize(self, text: str) -> list[TokenPiece]:
        """Split text into known words and single bytes, without losing a character."""

        pieces: list[TokenPiece] = []
        start = 0
        while start < len(text):
            for end in range(min(len(text), start + self.longest_word), start, -1):
                token_id = self.word_ids.get(text[start:end])
                if token_id is not None and not text[end : end + 1].isalnum():
                    pieces.append(
                        TokenPiece(id=token_id, text=text[start:end], start=start, end=end)
                    )
                    start = end
                    break
            else:
                character = text[start]
                encoded = character.encode("utf-8")
                for byte in encoded:
                    label = character if len(encoded) == 1 else f"<0x{byte:02X}>"
                    pieces.append(TokenPiece(id=byte, text=label, start=start, end=start + 1))
                start += 1
        return pieces

    def token_text(self, token_id: int) -> str:
        """Return one token's text."""

        if token_id >= BYTE_TOKENS:
            return self.card["words"][token_id - BYTE_TOKENS]["text"]
        return chr(token_id) if 32 <= token_id < 127 else f"<0x{token_id:02X}>"

    def _stored(self, values: Vector) -> Vector:
        if self.precision == "float64":
            return values
        shape = f"<{len(values)}f"
        return list(struct.unpack(shape, struct.pack(shape, *values)))

    def _mix(self, states: list[Vector], position: int, decay: float) -> Vector:
        weights = [1.0 / (1.0 + decay * (position - q)) for q in range(position + 1)]
        total = 0.0
        for weight in weights:
            total += weight
        mixed = []
        for axis in range(self.width):
            value = 0.0
            for q, weight in enumerate(weights):
                value += weight * states[q][axis]
            mixed.append(value / total)
        return mixed

    def _update(self, state: Vector, mixed: Vector, layer: dict[str, float]) -> Vector:
        agreement = [state[i] * mixed[i] for i in range(self.concepts)]
        whole = 0.0
        for value in agreement:
            whole += value
        competition = self.card["competition"]
        updated = []
        for i in range(self.width):
            push = layer["copy"] * mixed[i]
            if i < self.concepts:
                push += layer["gain"] * (
                    agreement[i] - competition * state[i] * (whole - agreement[i])
                )
            row = self.crosstalk[i]
            for j in range(self.width):
                push += row[j] * mixed[j]
            updated.append(state[i] + layer["step"] * push / (1.0 + abs(push)))
        return updated

    def forward(
        self,
        tokens: tuple[int, ...],
        edits: dict[Location, Edit] | None = None,
        restore: Trace | None = None,
    ) -> Trace:
        """Run every visit, or resume from an untouched trace just before the first edit."""

        edits = edits or {}
        length = len(tokens)
        if not 1 <= length <= self.card["max_tokens"]:
            raise ValueError(f"Inputs must hold 1 to {self.card['max_tokens']} tokens.")
        first_visit, first_position = 0, 0
        if restore is not None:
            if restore.tokens != tokens:
                raise ValueError("The saved state belongs to a different input.")
            if not edits:
                return restore
            first_visit = min(visit for visit, _, _ in edits)
            first_position = min(position for _, _, position in edits)
        mixes = restore.mixes[:first_visit] if restore else []
        residuals = restore.residuals[:first_visit] if restore else []
        states = residuals[-1] if residuals else [self.embeddings[token] for token in tokens]
        for visit in range(first_visit, len(self.visits)):
            layer = self.layers[self.visits[visit][0]]
            # Mixing only looks backwards, so positions before the first edit cannot change.
            mixed_row = restore.mixes[visit][:first_position] if restore else []
            state_row = restore.residuals[visit][:first_position] if restore else []
            for position in range(first_position, length):
                mixed = self._stored(self._mix(states, position, layer["decay"]))
                if edit := edits.get((visit, MIX_OUTPUT, position)):
                    mixed = self._stored(edit(mixed))
                state = self._stored(self._update(states[position], mixed, layer))
                if edit := edits.get((visit, AFTER_LAYER, position)):
                    state = self._stored(edit(state))
                mixed_row.append(mixed)
                state_row.append(state)
            mixes.append(mixed_row)
            residuals.append(state_row)
            states = state_row
        return Trace(tokens=tokens, mixes=mixes, residuals=residuals)

    def scores(self, trace: Trace, position: int) -> Vector:
        """Return next-token scores for the whole vocabulary."""

        state = trace.residuals[-1][position]
        square = 0.0
        for value in state:
            square += value * value
        rms = math.sqrt(square / self.width + self.card["norm_epsilon"])
        scale = self.card["score_scale"] / rms
        scores = []
        for token, loads in enumerate(self._output_columns):
            value = 0.0
            for axis, load in loads:
                value += load * state[axis]
            scores.append(scale * value + self.bias[token])
        return self._stored(scores)
