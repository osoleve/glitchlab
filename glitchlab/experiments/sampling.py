"""Portable seeded draws.

Language runtimes disagree about what a seed means, so every random choice in an
experiment is a hash: anyone with SHA-256 gets the same numbers.
"""

from __future__ import annotations

import hashlib


def _word(seed: int, label: str, index: int) -> int:
    return int.from_bytes(hashlib.sha256(f"{seed}:{label}:{index}".encode()).digest()[:8], "big")


def uniform(seed: int, label: str, index: int) -> float:
    """Return a number in [0, 1) with 53 random bits."""

    return (_word(seed, label, index) >> 11) / 2**53


def sign(seed: int, label: str, index: int) -> float:
    """Return −1 or +1."""

    return 1.0 if _word(seed, label, index) >> 63 else -1.0


def derived_seed(seed: int, label: str) -> int:
    """Return a 53-bit seed for one named use."""

    return _word(seed, label, 0) >> 11


def random_vector(seed: int, label: str, width: int, norm: float) -> list[float]:
    """Return a random ±1 direction rescaled to an exact length."""

    size = norm / width**0.5
    return [size * sign(seed, label, index) for index in range(width)]
